#!/usr/bin/env python3
"""Pack the payload ramdisk into a boot image and record what came out.

AGENTS.md asks for header_version 3 and says the image is made by a bootimage script rather than by
`unixnu bootimg`, whose default header is version 0 (scripts/unixnu/bootimg.py, DEFAULTS). The generator
that exists in the uefi-fuxi checkout is Resources/Scripts/mkbootimg.py - the AOSP one - which writes v3 when
asked. There is no uefi-fuxi/scripts/bootimage.py in that repository, so the name AGENTS.md uses has never
resolved on a clean checkout.

The report is written from the image, not from the arguments: header_version is read back out of the 40th
byte of what mkbootimg produced, so check-deliverable.py is checking the file rather than a claim about it.
"""
import argparse
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

MAGIC = b'ANDROID!'
# boot_img_hdr_v3: magic[8], kernel_size, ramdisk_size, os_version, header_size, reserved[4] (16 bytes),
# then header_version. So the version is at 40 and the ramdisk length at 12.
VERSION_AT = 40
RAMDISK_SIZE_AT = 12


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--mkbootimg', type=Path, required=True,
                        help='the mkbootimg.py to run (uefi-fuxi/Resources/Scripts/mkbootimg.py)')
    parser.add_argument('--ramdisk', type=Path, required=True, help='payload.img')
    parser.add_argument('--output', type=Path, required=True, help='boot.img to write')
    parser.add_argument('--report', type=Path, required=True, help='bootimage.json to write')
    args = parser.parse_args()
    # Fixed rather than an option: this packs this project's deliverable, and AGENTS.md names 3. An option
    # here would only make it possible to build an image the deliverable check then rejects.
    header_version = 3

    if not args.mkbootimg.is_file():
        raise SystemExit(f'{args.mkbootimg} is missing; check the uefi-fuxi checkout')
    if not args.ramdisk.is_file():
        raise SystemExit(f'{args.ramdisk} is missing; build the payload first')

    args.output.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(args.mkbootimg),
               '--ramdisk', str(args.ramdisk),
               '--header_version', str(header_version),
               '-o', str(args.output)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit('mkbootimg failed (' + str(result.returncode) + '):\n' +
                         (result.stderr or result.stdout)[-1500:])

    image = args.output.read_bytes()
    if image[:8] != MAGIC:
        raise SystemExit('the image does not start with ANDROID!')
    version = struct.unpack_from('<I', image, VERSION_AT)[0]
    ramdisk_size = struct.unpack_from('<I', image, RAMDISK_SIZE_AT)[0]
    # The whole point of asking for v3 is that the consumer checks it; refusing here means a v0 image never
    # reaches the deliverable check as a surprise, and the failure names the version actually written.
    if version != header_version:
        raise SystemExit(f'mkbootimg wrote header_version {version}, not {header_version}')
    # v3 pads the ramdisk to a 4096-byte boundary and appends no signature; a short image means the ramdisk
    # was truncated on the way in.
    expected = 4096 + ((ramdisk_size + 4095) // 4096) * 4096
    if len(image) < expected:
        raise SystemExit(f'the image is {len(image)} bytes, shorter than the {expected} its header describes')

    report = {
        'header_version': version,
        'ramdisk_size': ramdisk_size,
        'image_size': len(image),
        'image_sha256': hashlib.sha256(image).hexdigest(),
        'generator': args.mkbootimg.name,
        'generator_sha256': hashlib.sha256(args.mkbootimg.read_bytes()).hexdigest(),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    print(f'{args.output}: {len(image)} bytes, header_version {version}, ramdisk {ramdisk_size} bytes')
    print(f'{args.report}: {report["image_sha256"]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
