#!/usr/bin/env python3
"""Assemble the boot image fuxi's ABL accepts.

usage: make-boot-image.py --uefi <checkout> --firmware FD --payload payload.img \
                          --dtb fuxi.dtb --output boot.img --report bootimage.json

Three constraints measured on this board, from the earlier port's device work (fuxi_touch_panel_porting.md).
A stock mkbootimg invocation satisfies none of them:

  * the container is v0. `fastboot boot` rejects v4 with "Invalid Parameter", and the v3 image the first
    runs shipped comes back "Bad Buffer Size" - the ABL's later-header paths do not carry this board.
  * text_offset in the shim's ARM64 header is 0. A firmware base address there is rejected with "Load
    Error"; the shim is position independent and copies the volume to the firmware base itself.
  * the payload rides in the kernel field, not the ramdisk field. The ABL leaves the boot image's ramdisk
    in vendor_boot, where the firmware cannot read it.

So the kernel field is gzip(shim + firmware volume + payload) with the device tree appended after the
gzip stream, and the ramdisk field holds the firmware checkout's own placeholder.

The shim is compiled here rather than taken from a checkout of the build driver: it is BootShim.S from
the UEFI repository, one object, with four macros. Building it against this image's own firmware volume is
what makes the ARM64 header's size field cover the payload, which is the thing the loader reads.
"""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

MAGIC = b'ANDROID!'
# boot_img_hdr (v0): magic[8], kernel_size, kernel_addr, ramdisk_size, ramdisk_addr, second_size,
# second_addr, tags_addr, page_size, header_version, os_version, name[16], cmdline[512], id[8], ...
HEADER_FIELDS_AT = 8


def which(*names):
    # Homebrew installs llvm as keg-only: `brew install llvm` puts llvm-objcopy/llvm-nm under
    # $(brew --prefix llvm)/bin but deliberately does not symlink them into PATH (the CI log says
    # "llvm is keg-only, which means it was not symlinked into /opt/homebrew"). Looking only at
    # PATH therefore fails here even though the tools are installed. Build the extra search path
    # from the runner's HOMEBREW_PREFIX and the standard Intel/Apple Silicon locations; ask brew
    # itself first when available so a non-default prefix is honoured too. This stays on the fuxi
    # side: unixnu/uefi-fuxi are read-only checkouts and the workflow installs llvm already.
    extra = []
    try:
        prefix = subprocess.run(['brew', '--prefix', 'llvm'], check=True, capture_output=True,
                                text=True, timeout=30).stdout.strip()
        if prefix:
            extra.append(str(Path(prefix) / 'bin'))
    except (OSError, subprocess.SubprocessError):
        pass  # brew not installed (local tests) or returned no prefix
    for prefix in (os.environ.get('HOMEBREW_PREFIX'), '/opt/homebrew', '/usr/local'):
        if prefix:
            extra.append(str(Path(prefix) / 'opt' / 'llvm' / 'bin'))

    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for name in names:
        for directory in extra:
            found = shutil.which(name, path=directory)
            if found:
                return found
    raise SystemExit(f'none of {", ".join(names)} is on PATH or in a Homebrew llvm prefix')


def compile_shim(uefi, fd_base, fd_size, text_offset, scratch, requires_header=True):
    """Build BootShim.S against this image's firmware volume and return the bytes."""
    source = uefi / 'BootShim/BootShim.S'
    if not source.is_file():
        raise SystemExit(f'{source} is missing; --uefi must be a Mu-Silicium checkout')
    clang = which('clang')
    objcopy = which('llvm-objcopy', 'aarch64-elf-objcopy', 'objcopy')
    nm = which('llvm-nm', 'aarch64-elf-nm', 'nm')

    obj = scratch / 'shim.o'
    defines = [f'-DFD_BASE={fd_base}', f'-DFD_SIZE={fd_size}',
               f'-DREQUIRES_KERNEL_HEADER={int(requires_header)}', f'-DTEXT_OFFSET={text_offset}']
    subprocess.run([clang, '--target=aarch64-none-elf', '-c', *defines, str(source), '-o', str(obj)],
                   check=True, capture_output=True)
    shim_bin = scratch / 'shim.bin'
    subprocess.run([objcopy, '-O', 'binary', str(obj), str(shim_bin)], check=True, capture_output=True)
    shim = shim_bin.read_bytes()

    # The loader takes the size at 0x10 as everything it must read. _Payload marks where the firmware
    # volume begins, so a padding byte between the label and the end of the binary would make that size
    # describe less than what follows.
    symbols = subprocess.run([nm, '-n', str(obj)], check=True, capture_output=True, text=True).stdout
    payload_at = next((int(line.split()[0], 16) for line in symbols.splitlines()
                       if line.endswith(' _Payload')), None)
    if payload_at != len(shim):
        raise SystemExit(f'BootShim _Payload is at {payload_at}, the binary is {len(shim)} bytes')

    if requires_header and shim[56:60] != b'ARM\x64':
        raise SystemExit('the shim has no ARM64 magic at 0x38; TEXT_OFFSET was not compiled in')
    return shim


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--uefi', type=Path, required=True, help='Mu-Silicium checkout (uefi-fuxi)')
    parser.add_argument('--firmware', type=Path, required=True, help='SILICIUM_UEFI.fd')
    parser.add_argument('--payload', type=Path, required=True, help='payload.img (the FAT32 volume)')
    parser.add_argument('--dtb', type=Path, required=True, help='the device tree the ABL expects')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--fd-base', type=lambda v: int(v, 0), required=True)
    parser.add_argument('--page-size', type=int, default=4096)
    parser.add_argument('--base', type=lambda v: int(v, 0), default=0)
    parser.add_argument('--kernel-offset', type=lambda v: int(v, 0), default=0x8000)
    parser.add_argument('--tags-offset', type=lambda v: int(v, 0), default=0x1e00000)
    parser.add_argument('--text-offset', type=lambda v: int(v, 0), default=0)
    parser.add_argument('--cmdline', default='')
    args = parser.parse_args()

    for path in (args.firmware, args.payload, args.dtb):
        if not path.is_file():
            raise SystemExit(f'{path} is missing')
    firmware = args.firmware.read_bytes()
    payload = args.payload.read_bytes()
    dtb = args.dtb.read_bytes()
    # The payload is the FAT volume `unixnu build payload` writes. A FAT32 boot sector names the type at
    # 82; a FAT12/16 one names it at 54. Checking the wrong offset here would reject a good volume and
    # accept a bad one, and the failure would arrive as a firmware that finds no payload.
    if payload[82:87] != b'FAT32' and payload[54:59] not in (b'FAT16', b'FAT12'):
        raise SystemExit(f'{args.payload} is not a FAT volume; build the payload first')
    if dtb[:4] != b'\xd0\x0d\xfe\xed' or struct.unpack_from('>I', dtb, 4)[0] != len(dtb):
        raise SystemExit(f'{args.dtb} is not a compiled device tree')

    # The firmware checkout's own placeholder is what the reference recipe boots: the ABL keeps its
    # ramdisk in vendor_boot, so anything real there never reaches the firmware.
    placeholder = args.uefi / 'Resources/ramdisk'
    if not placeholder.is_file():
        raise SystemExit(f'{placeholder} is missing; the ABL needs the firmware checkout\'s ramdisk')
    ramdisk_placeholder = placeholder.read_bytes()

    with tempfile.TemporaryDirectory(prefix='fuxi-bootimg-') as scratch_name:
        scratch = Path(scratch_name)
        shim = compile_shim(args.uefi, args.fd_base, len(firmware), args.text_offset, scratch)

        # The shim reads only what its ARM64 header describes, so the size has to include the payload.
        combined = bytearray(shim + firmware + payload)
        struct.pack_into('<Q', combined, 8, args.text_offset)
        struct.pack_into('<Q', combined, 16, len(combined))
        packed = gzip.compress(bytes(combined), 9, mtime=0)
        kernel = packed + dtb

    def pad(blob, page):
        return blob + bytes(-len(blob) % page)

    header = bytearray(args.page_size)
    header[0:8] = MAGIC
    struct.pack_into('<10I', header, HEADER_FIELDS_AT,
                     len(kernel),
                     args.base + args.kernel_offset,
                     len(ramdisk_placeholder),
                     args.base + 0x01000000,
                     0,
                     0,
                     args.base + args.tags_offset,
                     args.page_size,
                     0,                      # header_version: v0 is what this ABL boots
                     0)
    cmdline = args.cmdline.encode()
    if len(cmdline) > 511:
        raise SystemExit(f'the cmdline is {len(cmdline)} bytes, over the 511 the header holds')
    header[56:56 + len(cmdline)] = cmdline

    image = bytes(header) + pad(kernel, args.page_size) + pad(ramdisk_placeholder, args.page_size)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(image)

    # Read the layout back out of the file, so the report describes the image rather than the plan.
    written = args.output.read_bytes()
    (kernel_size, kernel_addr, ramdisk_size, _, second_size, _, tags, page,
     version, _) = struct.unpack_from('<10I', written, HEADER_FIELDS_AT)
    if written[:8] != MAGIC:
        raise SystemExit('the image does not start with ANDROID!')
    if version != 0:
        raise SystemExit(f'header_version came out {version}, not 0')
    if second_size:
        raise SystemExit('a second stage was written; the ABL does not expect one')
    if kernel_addr != args.base + args.kernel_offset or tags != args.base + args.tags_offset:
        raise SystemExit('the load addresses did not land where board.toml puts them')

    region = written[page:page + kernel_size]
    if region[len(region) - len(dtb):] != dtb:
        raise SystemExit('the device tree is not at the end of the kernel region')
    # The device tree follows the gzip stream inside the same field. GzipFile reads members until the input
    # runs out, so it would take the tree's first bytes for a second member's header and fail; a decompress
    # object stops at the end of the one stream and leaves the rest in unused_data.
    inflater = zlib.decompressobj(zlib.MAX_WBITS | 16)
    unpacked = inflater.decompress(region) + inflater.flush()
    if not inflater.eof:
        raise SystemExit('the gzip stream does not end inside the kernel region')
    if inflater.unused_data != dtb:
        raise SystemExit('the device tree does not follow the gzip stream')
    # The first 24 bytes are rewritten on purpose: text_offset at 8 and the total size at 16. Everything
    # after them has to be the shim exactly, which is what says the volume follows it.
    if unpacked[:8] != shim[:8] or unpacked[24:len(shim)] != shim[24:]:
        raise SystemExit('the shim does not lead the unpacked kernel region')
    if struct.unpack_from('<Q', unpacked, 16)[0] != len(unpacked):
        raise SystemExit('the shim ARM64 header does not describe what it carries')
    if unpacked[len(shim):len(shim) + len(firmware)] != firmware:
        raise SystemExit('the firmware volume is not directly behind the shim')

    report = {
        'header_version': version,
        'page_size': page,
        'kernel_size': kernel_size,
        'kernel_addr': kernel_addr,
        'tags_addr': tags,
        'ramdisk_size': ramdisk_size,
        'image_size': len(written),
        'image_sha256': hashlib.sha256(written).hexdigest(),
        'kernel_sha256': hashlib.sha256(region).hexdigest(),
        'shim_bytes': len(shim),
        'firmware_bytes': len(firmware),
        'payload_bytes': len(payload),
        'dtb_bytes': len(dtb),
        'payload_in': 'kernel',
        'text_offset': args.text_offset,
        'fd_base': args.fd_base,
        'firmware_sha256': hashlib.sha256(firmware).hexdigest(),
        'payload_sha256': hashlib.sha256(payload).hexdigest(),
        'dtb_sha256': hashlib.sha256(dtb).hexdigest(),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')

    print(f'{args.output}: {len(written)} bytes, header v{version}, page {page}')
    print(f'  kernel {kernel_size} = gzip(shim {len(shim)} + firmware {len(firmware)} '
          f'+ payload {len(payload)}) + dtb {len(dtb)}')
    print(f'  ramdisk {ramdisk_size} (the firmware checkout\'s placeholder)')
    print(f'  {args.report}: {report["image_sha256"]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
