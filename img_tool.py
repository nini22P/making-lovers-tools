import argparse
import io
import os
import struct
import pngquant_py
from PIL import Image

ENC = 'cp932'
ENDIAN = 'little'
DEFAULT_STR_PAD = 64
ARC_PAD_EXT = 64
DEFAULT_TILE_SIZE = 128


class ExtHeader:
    """EXT0 64-byte texture header."""

    SIZE = 64

    def __init__(self):
        self.raw_data = bytearray(self.SIZE)
        self.raw_data[0:4] = b'EXT0'
        self.raw_data[0x1C:0x20] = bytes.fromhex("F1D8FFFF")
        self.raw_data[0x20:0x24] = bytes.fromhex("F1D8FFFF")

        self.x_offset = 0.0
        self.y_offset = 0.0
        self.tex_width = 0
        self.tex_height = 0
        self.canvas_width = 0
        self.canvas_height = 0
        self.bit_depth = 32

    @classmethod
    def parse(cls, data):
        if len(data) < cls.SIZE or data[0:3] != b'EXT':
            return None
        version = data[3:4]
        if version != b'0':
            print(f"[Skip] Unsupported version: EXT{version.decode(errors='ignore')}")
            return None

        h = cls()
        h.raw_data = bytearray(data[:cls.SIZE])
        h.x_offset = struct.unpack_from('<f', data, 0x04)[0]
        h.y_offset = struct.unpack_from('<f', data, 0x08)[0]
        h.tex_width = struct.unpack_from('<I', data, 0x0C)[0]
        h.tex_height = struct.unpack_from('<I', data, 0x10)[0]
        h.canvas_width = struct.unpack_from('<I', data, 0x14)[0]
        h.canvas_height = struct.unpack_from('<I', data, 0x18)[0]
        h.bit_depth = struct.unpack_from('<I', data, 0x24)[0]

        if h.bit_depth not in (8, 24, 32):
            print(f"[Skip] Unsupported bit depth: {h.bit_depth}")
            return None
        return h

    def update_dims(self, width, height, bit_depth):
        self.tex_width = width
        self.tex_height = height
        self.bit_depth = bit_depth
        struct.pack_into('<I', self.raw_data, 0x0C, width)
        struct.pack_into('<I', self.raw_data, 0x10, height)
        struct.pack_into('<I', self.raw_data, 0x24, bit_depth)

    def set_canvas_info(self, canvas_w, canvas_h, x_off=0.0, y_off=0.0):
        self.canvas_width = canvas_w
        self.canvas_height = canvas_h
        self.x_offset = x_off
        self.y_offset = y_off
        struct.pack_into('<f', self.raw_data, 0x04, x_off)
        struct.pack_into('<f', self.raw_data, 0x08, y_off)
        struct.pack_into('<I', self.raw_data, 0x14, canvas_w)
        struct.pack_into('<I', self.raw_data, 0x18, canvas_h)

    def to_bytes(self):
        return bytes(self.raw_data)


def bytes_to_image(ext_bytes):
    header = ExtHeader.parse(ext_bytes[:ExtHeader.SIZE])
    if not header:
        return None, None

    pixel_data = ext_bytes[ExtHeader.SIZE:]
    try:
        if header.bit_depth == 32:
            img = Image.frombytes('RGBA', (header.tex_width, header.tex_height), pixel_data, 'raw', 'BGRA')
        elif header.bit_depth == 24:
            img = Image.frombytes('RGB', (header.tex_width, header.tex_height), pixel_data, 'raw', 'BGR')
        elif header.bit_depth == 8:
            if len(pixel_data) < 1024:
                return None, None
            palette_data = pixel_data[:1024]
            index_data = pixel_data[1024:]

            pil_palette = []
            palette_alphas = []
            has_alpha = False
            for i in range(0, 1024, 4):
                b, g, r, a = palette_data[i:i + 4]
                pil_palette.extend([r, g, b])
                palette_alphas.append(a)
                if a < 255:
                    has_alpha = True

            img = Image.frombytes('P', (header.tex_width, header.tex_height), index_data)
            img.putpalette(pil_palette)
            if has_alpha:
                img.info['transparency'] = bytes(palette_alphas)
        else:
            return None, None
        return img, header
    except Exception as e:
        print(f"[Warn] Image create failed: {e}")
        return None, None


def quantize_image(img):
    try:
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        quantized_bytes = pngquant_py.quantize(buf.getvalue())
        return Image.open(io.BytesIO(quantized_bytes))
    except Exception as e:
        print(f"[Warn] pngquant_py failed, using original image: {e}")
        return img


def image_to_bytes(img, header_template=None):
    img = quantize_image(img)
    width, height = img.size
    if header_template:
        header = header_template
    else:
        header = ExtHeader()
        header.set_canvas_info(width, height)

    body_data = bytearray()
    if img.mode == 'P':
        target_depth = 8
        palette = img.getpalette() or []
        if len(palette) < 768:
            palette.extend([0] * (768 - len(palette)))
        transparency = img.info.get('transparency')

        for i in range(256):
            r, g, b = palette[i * 3:i * 3 + 3]
            a = 255
            if transparency is not None:
                if isinstance(transparency, bytes) and i < len(transparency):
                    a = transparency[i]
                elif isinstance(transparency, int) and i == transparency:
                    a = 0
            body_data.extend([b, g, r, a])
        body_data.extend(img.tobytes())
    elif img.mode == 'RGB':
        target_depth = 24
        body_data.extend(img.tobytes("raw", "BGR"))
    else:
        target_depth = 32
        if img.mode != 'RGBA':
            img = img.convert('RGBA')
        body_data.extend(img.tobytes("raw", "BGRA"))

    header.update_dims(width, height, target_depth)
    return header.to_bytes() + body_data


def decode_ext_file(src_path, dst_path):
    try:
        with open(src_path, 'rb') as f:
            data = f.read()
        img, header = bytes_to_image(data)
        if not img or not header:
            return False
        dst_parent = os.path.dirname(dst_path)
        if dst_parent:
            os.makedirs(dst_parent, exist_ok=True)
        img.save(dst_path)
        print(f"[Decoded] {os.path.basename(src_path)} ({header.tex_width}x{header.tex_height}, {header.bit_depth}bpp)")
        return True
    except Exception as e:
        print(f"[Err] {src_path}: {e}")
        return False


def parse_info_bin(data):
    if len(data) < 16:
        return None
    total_w = int.from_bytes(data[0:4], ENDIAN)
    total_h = int.from_bytes(data[4:8], ENDIAN)
    count = int.from_bytes(data[8:12], ENDIAN)

    entries = []
    offset = 16
    for _ in range(count):
        if offset + 16 > len(data):
            break
        x = int.from_bytes(data[offset:offset + 4], ENDIAN)
        y = int.from_bytes(data[offset + 4:offset + 8], ENDIAN)
        w = int.from_bytes(data[offset + 8:offset + 12], ENDIAN)
        h = int.from_bytes(data[offset + 12:offset + 16], ENDIAN)
        entries.append({'x': x, 'y': y, 'w': w, 'h': h})
        offset += 16

    return total_w, total_h, entries


def make_bin_ext(total_w, total_h, entries):
    buffer = io.BytesIO()
    buffer.write(total_w.to_bytes(4, ENDIAN))
    buffer.write(total_h.to_bytes(4, ENDIAN))
    buffer.write(len(entries).to_bytes(4, ENDIAN))
    buffer.write(b'\xcc\xcc\xcc\xcc')

    for e in entries:
        buffer.write(int(e['x']).to_bytes(4, ENDIAN))
        buffer.write(int(e['y']).to_bytes(4, ENDIAN))
        buffer.write(int(e['w']).to_bytes(4, ENDIAN))
        buffer.write(int(e['h']).to_bytes(4, ENDIAN))

    return buffer.getvalue()


def read_arc_entries(arc_path, str_pad=DEFAULT_STR_PAD):
    with open(arc_path, 'rb') as f:
        header = f.read(8)
        if len(header) < 8:
            return None, None
        index_len = int.from_bytes(header[0:4], ENDIAN)
        file_count = int.from_bytes(header[4:8], ENDIAN)
        if file_count > 0 and (index_len - 8) % file_count == 0:
            detected_pad = (index_len - 8) // file_count - 8
            if 0 < detected_pad <= 256:
                str_pad = detected_pad

        indices = []
        for _ in range(file_count):
            name_bytes = f.read(str_pad)
            name = name_bytes.split(b'\x00')[0].decode(ENC, errors='ignore')
            size = int.from_bytes(f.read(4), ENDIAN)
            offset = int.from_bytes(f.read(4), ENDIAN)
            indices.append({'name': name, 'size': size, 'offset': offset})

        files_in_arc = []
        for info in indices:
            f.seek(info['offset'])
            files_in_arc.append({
                'name': info['name'],
                'offset': info['offset'],
                'data': f.read(info['size']),
            })
        return str_pad, files_in_arc


def inspect_orig_arc(orig_path):
    if not os.path.isfile(orig_path):
        return None
    str_pad, files_in_arc = read_arc_entries(orig_path)
    if files_in_arc is None or not files_in_arc:
        return None

    align_pad = ARC_PAD_EXT
    for candidate in (64, 32, 16, 8, 4):
        if all(e['offset'] % candidate == 0 for e in files_in_arc):
            align_pad = candidate
            break

    info_entry = next((e for e in files_in_arc if e['name'].lower() == 'info.bin'), None)
    tile_size = DEFAULT_TILE_SIZE
    has_info = info_entry is not None
    if info_entry:
        parsed = parse_info_bin(info_entry['data'])
        if parsed and parsed[2]:
            first_tile = parsed[2][0]
            if len(parsed[2]) > 1:
                tile_size = max(first_tile['w'], first_tile['h'])
            elif first_tile['w'] > 0 and first_tile['h'] > 0:
                tile_size = max(first_tile['w'], first_tile['h'], DEFAULT_TILE_SIZE)

    ext_headers = {}
    for e in files_in_arc:
        if e['name'].lower().endswith('.ext') and len(e['data']) >= ExtHeader.SIZE:
            hdr = ExtHeader.parse(e['data'][:ExtHeader.SIZE])
            if hdr:
                ext_headers[e['name'].lower()] = hdr

    return {
        'has_info': has_info,
        'str_pad': str_pad,
        'align_pad': align_pad,
        'tile_size': tile_size,
        'ext_headers': ext_headers,
    }


def write_arc(entries, output_path, str_pad=DEFAULT_STR_PAD, align_pad=ARC_PAD_EXT):
    out_parent = os.path.dirname(output_path)
    if out_parent:
        os.makedirs(out_parent, exist_ok=True)

    file_count = len(entries)
    entries_size = (str_pad + 8) * file_count

    with open(output_path, 'wb') as f:
        f.write((entries_size + 8).to_bytes(4, ENDIAN))
        f.write(file_count.to_bytes(4, ENDIAN))

        simulated_offset = f.tell() + entries_size
        file_offsets = []
        for entry in entries:
            pad_len = (align_pad - (simulated_offset % align_pad)) % align_pad
            simulated_offset += pad_len
            file_offsets.append((simulated_offset, pad_len))
            simulated_offset += len(entry['data'])

        for i, entry in enumerate(entries):
            name_bytes = entry['name'].encode(ENC)
            if len(name_bytes) > str_pad:
                name_bytes = name_bytes[:str_pad - 1]
            f.write(name_bytes + b'\x00')
            f.write(b'\xfe' * (str_pad - len(name_bytes) - 1))
            f.write(len(entry['data']).to_bytes(4, ENDIAN))
            f.write(file_offsets[i][0].to_bytes(4, ENDIAN))

        for i, entry in enumerate(entries):
            _offset, pad_len = file_offsets[i]
            if pad_len > 0:
                f.write(b'\x00' * pad_len)
            f.write(entry['data'])

    print(f"Pack done -> {output_path}")


def unpack_image_arc(arc_path, out_target, str_pad=DEFAULT_STR_PAD):
    print(f"Unpacking ARC: {arc_path}")
    _, files_in_arc = read_arc_entries(arc_path, str_pad)
    if files_in_arc is None:
        print("Error: Invalid ARC header.")
        return

    info_bin = next((e for e in files_in_arc if e['name'].lower() == 'info.bin'), None)
    if info_bin:
        parsed = parse_info_bin(info_bin['data'])
        if parsed is None:
            print("Error: Failed to parse info.bin")
            return
        total_w, total_h, tile_entries = parsed
        ext_files = [e for e in files_in_arc if e['name'].lower().endswith('.ext')]
        canvas = Image.new('RGBA', (total_w, total_h))

        for i, entry in enumerate(tile_entries):
            if i >= len(ext_files):
                break
            tile_img, _ = bytes_to_image(ext_files[i]['data'])
            if tile_img:
                if tile_img.mode != 'RGBA':
                    tile_img = tile_img.convert('RGBA')
                canvas.paste(tile_img, (entry['x'], entry['y']))
            else:
                print(f"  [Err] Failed to decode tile {i}")

        if os.path.isdir(out_target):
            out_file = os.path.join(out_target, os.path.splitext(os.path.basename(arc_path))[0] + '.png')
        else:
            out_file = out_target
        out_parent = os.path.dirname(out_file)
        if out_parent:
            os.makedirs(out_parent, exist_ok=True)
        canvas.save(out_file)
        print(f"Merged image saved to: {out_file}")
    else:
        out_dir = out_target if not out_target.lower().endswith('.png') else os.path.splitext(out_target)[0]
        os.makedirs(out_dir, exist_ok=True)
        for e in files_in_arc:
            if e['name'].lower().endswith('.ext'):
                img, _ = bytes_to_image(e['data'])
                if img:
                    dst_png = os.path.join(out_dir, os.path.splitext(e['name'])[0] + '.png')
                    img.save(dst_png)
                    print(f"  Decoded: {os.path.basename(dst_png)}")
                    continue
            out_p = os.path.join(out_dir, e['name'])
            with open(out_p, 'wb') as wf:
                wf.write(e['data'])
            print(f"  Extracted: {e['name']}")


def unpack_path(input_path, output_path, str_pad=DEFAULT_STR_PAD):
    if os.path.isfile(input_path):
        low = input_path.lower()
        if low.endswith('.arc'):
            unpack_image_arc(input_path, output_path, str_pad)
        elif low.endswith('.ext'):
            dst = output_path if output_path.lower().endswith('.png') else os.path.join(
                output_path, os.path.splitext(os.path.basename(input_path))[0] + '.png'
            )
            decode_ext_file(input_path, dst)
        else:
            print(f"Error: Unsupported file type: {input_path}")
        return

    if not os.path.isdir(input_path):
        print(f"Error: Input path not found: {input_path}")
        return

    count = 0
    for root, _, files in os.walk(input_path):
        for fname in sorted(files):
            low = fname.lower()
            if not low.endswith(('.arc', '.ext')):
                continue
            src_path = os.path.join(root, fname)
            rel_path = os.path.relpath(src_path, input_path)
            rel_stem = os.path.splitext(rel_path)[0]
            if low.endswith('.arc'):
                _, files_in_arc = read_arc_entries(src_path, str_pad)
                has_info = bool(files_in_arc and any(e['name'].lower() == 'info.bin' for e in files_in_arc))
                target = os.path.join(output_path, rel_stem + '.png') if has_info else os.path.join(output_path, rel_stem)
                unpack_image_arc(src_path, target, str_pad)
            else:
                dst_png = os.path.join(output_path, rel_stem + '.png')
                decode_ext_file(src_path, dst_png)
            count += 1
    print(f"Batch unpack done: {count} image file(s) processed.")


def pack_sliced_arc(png_path, output_arc, str_pad=DEFAULT_STR_PAD, tile_size=DEFAULT_TILE_SIZE, align_pad=ARC_PAD_EXT):
    print(f"Slicing Image: {png_path} (Tile Size: {tile_size})")
    img = Image.open(png_path)
    total_w, total_h = img.size

    info_entries = []
    entries = []
    tile_idx = 0

    for y in range(0, total_h, tile_size):
        for x in range(0, total_w, tile_size):
            w = min(tile_size, total_w - x)
            h = min(tile_size, total_h - y)
            tile_img = img.crop((x, y, x + w, y + h))
            info_entries.append({'x': x, 'y': y, 'w': w, 'h': h})

            header = ExtHeader()
            header.set_canvas_info(total_w, total_h, float(x), float(y))
            ext_data = image_to_bytes(tile_img, header_template=header)
            entries.append({'name': f"{tile_idx:03d}.ext", 'data': ext_data})
            tile_idx += 1

    entries.insert(0, {'name': 'info.bin', 'data': make_bin_ext(total_w, total_h, info_entries)})
    write_arc(entries, output_arc, str_pad=str_pad, align_pad=align_pad)


def pack_multi_ext_arc(input_dir, output_arc, orig_info=None, str_pad=DEFAULT_STR_PAD, align_pad=ARC_PAD_EXT):
    print(f"Packing multi-image ARC folder: {input_dir}")
    entries = []
    ext_headers = orig_info['ext_headers'] if orig_info else {}

    for fname in sorted(os.listdir(input_dir)):
        fpath = os.path.join(input_dir, fname)
        if os.path.isdir(fpath) or fname.startswith('.'):
            continue
        if fname.lower().endswith('.png'):
            ext_name = os.path.splitext(fname)[0] + '.ext'
            img = Image.open(fpath)
            hdr = ext_headers.get(ext_name.lower())
            ext_data = image_to_bytes(img, header_template=hdr)
            entries.append({'name': ext_name, 'data': ext_data})
        else:
            with open(fpath, 'rb') as f:
                entries.append({'name': fname, 'data': f.read()})

    write_arc(entries, output_arc, str_pad=str_pad, align_pad=align_pad)


def encode_ext_with_orig(png_path, output_ext, orig_ext_path=None):
    img = Image.open(png_path)
    header_template = None
    if orig_ext_path and os.path.isfile(orig_ext_path):
        with open(orig_ext_path, 'rb') as f:
            header_template = ExtHeader.parse(f.read(ExtHeader.SIZE))
    ext_bytes = image_to_bytes(img, header_template=header_template)
    out_parent = os.path.dirname(output_ext)
    if out_parent:
        os.makedirs(out_parent, exist_ok=True)
    with open(output_ext, 'wb') as f:
        f.write(ext_bytes)
    print(f"[Encoded] {output_ext}")


def resolve_orig_for_png(rel_stem, orig_path):
    if not orig_path:
        return None, None
    if os.path.isfile(orig_path):
        low = orig_path.lower()
        if low.endswith('.arc'):
            return 'arc', orig_path
        if low.endswith('.ext'):
            return 'ext', orig_path
        return None, None

    if os.path.isdir(orig_path):
        arc_cand = os.path.join(orig_path, rel_stem + '.arc')
        if os.path.isfile(arc_cand):
            return 'arc', arc_cand
        ext_cand = os.path.join(orig_path, rel_stem + '.ext')
        if os.path.isfile(ext_cand):
            return 'ext', ext_cand
    return None, None


def pack_single_png(png_path, output_path, orig_path=None, fmt=None, str_pad=None, tile_size=None, align_pad=None):
    stem = os.path.splitext(os.path.basename(png_path))[0]
    kind, resolved_orig = resolve_orig_for_png(stem, orig_path)

    if fmt is not None:
        kind = fmt
    elif kind is None:
        if output_path.lower().endswith('.ext'):
            kind = 'ext'
        elif output_path.lower().endswith('.arc'):
            kind = 'arc'
        else:
            print(f"[Skip] Cannot determine target format for {png_path} (no match in --orig)")
            return False

    if kind == 'ext':
        dst = output_path if output_path.lower().endswith('.ext') else os.path.join(output_path, stem + '.ext')
        encode_ext_with_orig(png_path, dst, resolved_orig)
        return True

    orig_info = inspect_orig_arc(resolved_orig) if resolved_orig else None
    cur_str_pad = str_pad if str_pad is not None else (orig_info['str_pad'] if orig_info else DEFAULT_STR_PAD)
    cur_tile_size = tile_size if tile_size is not None else (orig_info['tile_size'] if orig_info else DEFAULT_TILE_SIZE)
    cur_align_pad = align_pad if align_pad is not None else (orig_info['align_pad'] if orig_info else ARC_PAD_EXT)
    dst = output_path if output_path.lower().endswith('.arc') else os.path.join(output_path, stem + '.arc')
    pack_sliced_arc(png_path, dst, str_pad=cur_str_pad, tile_size=cur_tile_size, align_pad=cur_align_pad)
    return True


def pack_path(input_path, output_path, orig_path=None, fmt=None, str_pad=None, tile_size=None):
    if os.path.isfile(input_path):
        pack_single_png(input_path, output_path, orig_path=orig_path, fmt=fmt, str_pad=str_pad, tile_size=tile_size)
        return

    if not os.path.isdir(input_path):
        print(f"Error: Input path not found: {input_path}")
        return

    # If --orig is a single non-sliced .arc (e.g. thumb.arc), pack directory into that single .arc
    if orig_path and os.path.isfile(orig_path) and orig_path.lower().endswith('.arc') and fmt is None:
        orig_info = inspect_orig_arc(orig_path)
        if orig_info and not orig_info['has_info']:
            cur_str_pad = str_pad if str_pad is not None else orig_info['str_pad']
            pack_multi_ext_arc(input_path, output_path, orig_info=orig_info, str_pad=cur_str_pad, align_pad=orig_info['align_pad'])
            return

    count = 0
    for root, dirs, files in os.walk(input_path):
        # Check if any subdirectory corresponds to a multi-ext .arc in --orig (e.g. thumb/ -> thumb.arc)
        if orig_path and os.path.isdir(orig_path):
            kept_dirs = []
            for dname in sorted(dirs):
                sub_dir = os.path.join(root, dname)
                rel_dir = os.path.relpath(sub_dir, input_path)
                cand_arc = os.path.join(orig_path, rel_dir + '.arc')
                if os.path.isfile(cand_arc):
                    orig_info = inspect_orig_arc(cand_arc)
                    if orig_info and not orig_info['has_info']:
                        dst_arc = os.path.join(output_path, rel_dir + '.arc')
                        cur_str_pad = str_pad if str_pad is not None else orig_info['str_pad']
                        pack_multi_ext_arc(sub_dir, dst_arc, orig_info=orig_info, str_pad=cur_str_pad, align_pad=orig_info['align_pad'])
                        count += 1
                        continue
                kept_dirs.append(dname)
            dirs[:] = kept_dirs

        for fname in sorted(files):
            if not fname.lower().endswith('.png'):
                continue
            src_png = os.path.join(root, fname)
            rel_path = os.path.relpath(src_png, input_path)
            rel_stem = os.path.splitext(rel_path)[0]
            kind, resolved_orig = resolve_orig_for_png(rel_stem, orig_path)

            if fmt is not None:
                kind = fmt
            if kind == 'ext':
                dst = os.path.join(output_path, rel_stem + '.ext')
                encode_ext_with_orig(src_png, dst, resolved_orig)
                count += 1
            elif kind == 'arc':
                orig_info = inspect_orig_arc(resolved_orig) if resolved_orig else None
                cur_str_pad = str_pad if str_pad is not None else (orig_info['str_pad'] if orig_info else DEFAULT_STR_PAD)
                cur_tile_size = tile_size if tile_size is not None else (orig_info['tile_size'] if orig_info else DEFAULT_TILE_SIZE)
                cur_align_pad = orig_info['align_pad'] if orig_info else ARC_PAD_EXT
                dst = os.path.join(output_path, rel_stem + '.arc')
                pack_sliced_arc(src_png, dst, str_pad=cur_str_pad, tile_size=cur_tile_size, align_pad=cur_align_pad)
                count += 1
            else:
                print(f"[Skip] No matching original in --orig for: {rel_path}")

    print(f"Batch pack done: {count} target(s) processed.")


def main():
    parser = argparse.ArgumentParser(description="Unified Image Tool (.arc & .ext)")
    subparsers = parser.add_subparsers(dest='command', help='Commands')

    unpack_parser = subparsers.add_parser('unpack', help='Unpack .arc / .ext (or folder) to .png')
    unpack_parser.add_argument('-i', '--input', required=True, help='Input .arc/.ext file or directory')
    unpack_parser.add_argument('-o', '--output', required=True, help='Output .png file or directory')
    unpack_parser.add_argument('--str-pad', type=int, default=DEFAULT_STR_PAD, help='STR PAD value (default: 64)')

    pack_parser = subparsers.add_parser('pack', help='Pack .png (or folder) back to .arc / .ext')
    pack_parser.add_argument('-i', '--input', required=True, help='Input .png file or directory')
    pack_parser.add_argument('-o', '--output', required=True, help='Output .arc/.ext file or directory')
    pack_parser.add_argument('--orig', default=None, help='Original .arc/.ext file or directory to auto-detect format and parameters')
    pack_parser.add_argument('-f', '--format', choices=['arc', 'ext'], default=None, help='Force output format (arc or ext) when --orig is not used')
    pack_parser.add_argument('--str-pad', type=int, default=None, help='Override STR PAD value')
    pack_parser.add_argument('--tile-size', type=int, default=None, help='Override tile size for sliced ARC')

    args = parser.parse_args()

    if args.command == 'unpack':
        unpack_path(args.input, args.output, args.str_pad)
    elif args.command == 'pack':
        pack_path(args.input, args.output, orig_path=args.orig, fmt=args.format, str_pad=args.str_pad, tile_size=args.tile_size)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
