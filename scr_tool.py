import argparse
import io
import os
import re

ENC = 'cp932'
ENDIAN = 'little'
DEFAULT_STR_PAD = 64
ARC_PAD_SCR = 8


def make_bin_scr(in_path):
    bin_name = '00_info.bin'
    print(f"Generating {bin_name} for script...")

    files = sorted(f for f in os.listdir(in_path) if f.endswith('.txt'))
    label_count = 0
    buffer = io.BytesIO()
    buffer.write(bytes(8))

    label_pattern = re.compile(r'<label\s+([^>]+)>', re.IGNORECASE)

    for file in files:
        with open(os.path.join(in_path, file), 'r', encoding=ENC, errors='ignore') as script:
            file_name_bytes = (file + '\x00').encode(ENC)
            label_ofs = 0
            for line in script:
                match = label_pattern.search(line)
                if match:
                    label_count += 1
                    extracted_label = match.group(1)
                    label_bytes = (extracted_label + '\x00').encode(ENC)
                    buffer.write(label_bytes)
                    buffer.write(b'\xfe' * (DEFAULT_STR_PAD - len(label_bytes)))
                    buffer.write(file_name_bytes)
                    buffer.write(b'\xfe' * (DEFAULT_STR_PAD - len(file_name_bytes)))
                    buffer.write(label_ofs.to_bytes(8, ENDIAN))
                label_ofs += len(line.encode(ENC)) + 1

    final_data = bytearray(buffer.getvalue())
    final_data[0:8] = label_count.to_bytes(8, ENDIAN)
    with open(os.path.join(in_path, bin_name), 'wb') as f:
        f.write(final_data)


def inspect_orig_scr_arc(orig_path):
    if not os.path.isfile(orig_path):
        return None
    with open(orig_path, 'rb') as f:
        header = f.read(8)
        if len(header) < 8:
            return None
        index_len = int.from_bytes(header[0:4], ENDIAN)
        file_count = int.from_bytes(header[4:8], ENDIAN)
        if file_count <= 0 or (index_len - 8) % file_count != 0:
            return None
        str_pad = (index_len - 8) // file_count - 8
        if str_pad <= 0 or str_pad > 256:
            return None

        offsets = []
        for _ in range(file_count):
            if len(f.read(str_pad)) < str_pad:
                return None
            f.seek(4, os.SEEK_CUR)
            offsets.append(int.from_bytes(f.read(4), ENDIAN))

        align_pad = ARC_PAD_SCR
        for candidate in (64, 32, 16, 8, 4):
            if all(o % candidate == 0 for o in offsets):
                align_pad = candidate
                break

    return {'str_pad': str_pad, 'align_pad': align_pad}


def unpack_scr_arc(arc_path, out_dir, str_pad):
    print(f"Unpacking script archive: {arc_path}")
    with open(arc_path, 'rb') as f:
        try:
            _index_len = int.from_bytes(f.read(4), ENDIAN)
            file_count = int.from_bytes(f.read(4), ENDIAN)
        except Exception:
            print("Error: Invalid ARC header.")
            return

        file_indices = []
        for _ in range(file_count):
            name_bytes = f.read(str_pad)
            name = name_bytes.split(b'\x00')[0].decode(ENC, errors='ignore')
            size = int.from_bytes(f.read(4), ENDIAN)
            offset = int.from_bytes(f.read(4), ENDIAN)
            file_indices.append({'name': name, 'size': size, 'offset': offset})

        os.makedirs(out_dir, exist_ok=True)
        for info in file_indices:
            f.seek(info['offset'])
            data = f.read(info['size'])
            out_p = os.path.join(out_dir, info['name'])
            with open(out_p, 'wb') as wf:
                wf.write(data)
            print(f"  Extracted: {info['name']}")


def pack_scr_arc(input_dir, output_path, str_pad, align_pad=ARC_PAD_SCR):
    if not os.path.isdir(input_dir):
        print(f"Error: Input must be a script directory: {input_dir}")
        return

    print(f"Packing script folder: {input_dir}")
    make_bin_scr(input_dir)

    entries = []
    file_list = sorted(f for f in os.listdir(input_dir) if not f.startswith('.'))
    for fname in file_list:
        fpath = os.path.join(input_dir, fname)
        if os.path.isdir(fpath) or fname == '00_info.bin':
            continue
        with open(fpath, 'rb') as f:
            entries.append({'name': fname, 'data': f.read()})

    with open(os.path.join(input_dir, '00_info.bin'), 'rb') as f:
        entries.insert(0, {'name': '00_info.bin', 'data': f.read()})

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


def main():
    parser = argparse.ArgumentParser(description="Script ARC Tool")
    subparsers = parser.add_subparsers(dest='command', help='Commands')

    unpack_parser = subparsers.add_parser('unpack', help='Unpack script .arc to folder')
    unpack_parser.add_argument('-i', '--input', required=True, help='Input script .arc file')
    unpack_parser.add_argument('-o', '--output', required=True, help='Output directory')
    unpack_parser.add_argument('--str-pad', type=int, default=DEFAULT_STR_PAD, help='STR PAD value (default: 64)')

    pack_parser = subparsers.add_parser('pack', help='Pack script folder to .arc')
    pack_parser.add_argument('-i', '--input', required=True, help='Input script directory')
    pack_parser.add_argument('-o', '--output', required=True, help='Output script .arc file')
    pack_parser.add_argument('--orig', default=None, help='Original script .arc file to auto-detect parameters')
    pack_parser.add_argument('--str-pad', type=int, default=None, help='STR PAD value (default: 64, or auto from --orig)')

    args = parser.parse_args()

    if args.command == 'unpack':
        unpack_scr_arc(args.input, args.output, args.str_pad)
    elif args.command == 'pack':
        orig_info = inspect_orig_scr_arc(args.orig) if args.orig else None
        str_pad = args.str_pad if args.str_pad is not None else (orig_info['str_pad'] if orig_info else DEFAULT_STR_PAD)
        align_pad = orig_info['align_pad'] if orig_info else ARC_PAD_SCR
        pack_scr_arc(args.input, args.output, str_pad, align_pad)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
