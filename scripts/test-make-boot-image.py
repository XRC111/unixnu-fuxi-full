#!/usr/bin/env python3
"""Exercise make-boot-image.py's assembly and verification without an aarch64 toolchain.

usage: test-make-boot-image.py

The script compiles BootShim.S with clang --target=aarch64-none-elf, which this host does not have. The
layout work that follows - the ARM64 size field, the gzip stream, the appended device tree, the v0 header,
and the read-back checks - is what can go wrong silently, so it is tested here by substituting a shim
built to the same shape: 64 bytes of ARM64 header with the magic at 0x38 and a _Payload label at its end.

Two cases. A correct build must pass every read-back. A payload dropped from the kernel field must be
caught, which is the failure that would otherwise reach the phone as a firmware finding no payload.
"""
import importlib.util
import os
import struct
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('make_boot_image', HERE / 'make-boot-image.py')
mbi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mbi)

failures = []


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        failures.append(what)


def fake_shim(size=512):
    shim = bytearray(size)
    struct.pack_into('<I', shim, 0, 0x14000010)
    struct.pack_into('<Q', shim, 8, 0)          # text_offset: the ABL rejects a firmware base here
    struct.pack_into('<Q', shim, 16, size)      # image_size, rewritten by the script
    shim[56:60] = b'ARM\x64'
    return bytes(shim)


def fake_fat(size=1 << 20):
    blob = bytearray(size)
    blob[0:3] = b'\xeb\x3c\x90'
    blob[3:11] = b'MSDOS5.0'
    struct.pack_into('<H', blob, 11, 512)
    struct.pack_into('<B', blob, 13, 8)
    struct.pack_into('<H', blob, 14, 32)
    struct.pack_into('<B', blob, 16, 2)
    blob[82:87] = b'FAT32'
    return bytes(blob)


def fake_dtb(size=4096):
    blob = bytearray(size)
    blob[0:4] = b'\xd0\x0d\xfe\xed'
    struct.pack_into('>I', blob, 4, size)
    return bytes(blob)


shim_bytes = fake_shim()
mbi.compile_shim = lambda uefi, fd_base, fd_size, text_offset, scratch, requires_header=True: shim_bytes

with tempfile.TemporaryDirectory() as tmp_name:
    tmp = Path(tmp_name)
    uefi = tmp / 'uefi'
    (uefi / 'BootShim').mkdir(parents=True)
    (uefi / 'BootShim/BootShim.S').write_text('# stub\n')
    (uefi / 'Resources').mkdir()
    (uefi / 'Resources/ramdisk').write_bytes(b'PLACE')

    firmware = tmp / 'fd.bin'
    firmware.write_bytes(bytearray(b'_FVH'.rjust(0x2c, b'\x5a')) + bytearray(0x300000 - 0x2c))
    payload = tmp / 'payload.img'
    payload.write_bytes(fake_fat())
    dtb = tmp / 'fuxi.dtb'
    dtb.write_bytes(fake_dtb())
    out = tmp / 'boot.img'
    report = tmp / 'bootimage.json'

    argv = ['make-boot-image.py', '--uefi', str(uefi), '--firmware', str(firmware),
            '--payload', str(payload), '--dtb', str(dtb), '--output', str(out),
            '--report', str(report), '--fd-base', '0xA7100000', '--text-offset', '0']
    sys.argv = argv
    code = mbi.main()
    check(code == 0, 'the good build returns 0')

    image = out.read_bytes()
    (kernel_size, kernel_addr, ramdisk_size, _, second_size, _, tags, page,
     version, _) = struct.unpack_from('<10I', image, 8)
    check(image[:8] == b'ANDROID!', 'the image starts with ANDROID!')
    check(version == 0, f'header_version is 0 (got {version})')
    check(page == 4096, f'page size is 4096 (got {page})')
    check(second_size == 0, 'no second stage')
    check(kernel_addr == 0x8000, f'kernel_addr is base+kernel_offset (got {kernel_addr:#x})')
    check(tags == 0x1e00000, f'tags_addr is base+tags_offset (got {tags:#x})')
    check(ramdisk_size == 5, f'the ramdisk is the firmware placeholder (got {ramdisk_size})')
    # The field is gzip, so its length says nothing about the payload's; what says the payload is in there
    # is the inflated size: the shim, then the volume, then the payload, exactly.
    import gzip as _gzip, io as _io, zlib as _zlib
    region = image[page:page + kernel_size]
    inflater = _zlib.decompressobj(_zlib.MAX_WBITS | 16)
    inflated = inflater.decompress(region) + inflater.flush()
    check(len(inflated) == len(shim_bytes) + 0x300000 + len(fake_fat()),
          f'the kernel field inflates to shim + firmware + payload (got {len(inflated)})')
    check(inflater.unused_data == fake_dtb(), 'the device tree is what follows the gzip stream')

    report_json = __import__('json').loads(report.read_text())
    check(report_json['payload_in'] == 'kernel', 'the report says the payload is in the kernel field')
    check(report_json['header_version'] == 0, 'the report says header_version 0')
    check(report_json['shim_bytes'] == len(shim_bytes), 'the report counts the shim')

    # The same assembly with the payload left out has to be refused, not shipped.
    argv_no_payload = list(argv)
    argv_no_payload[argv_no_payload.index('--payload') + 1] = str(dtb)  # not a FAT volume
    sys.argv = argv_no_payload
    try:
        mbi.main()
        check(False, 'a non-FAT payload is refused')
    except SystemExit as error:
        check('not a FAT volume' in str(error), 'a non-FAT payload is refused')

# Homebrew ships llvm keg-only, so llvm-objcopy/llvm-nm are installed but never linked into PATH.
# Reproduce that layout: an empty PATH plus a fake keg-only prefix that holds the tools. which() must
# find them through the prefix, which is what run 81 died on ("none of llvm-objcopy ... is on PATH").
with tempfile.TemporaryDirectory() as keg_name:
    keg = Path(keg_name)
    llvm_bin = keg / 'opt' / 'llvm' / 'bin'
    llvm_bin.mkdir(parents=True)
    for tool in ('llvm-objcopy', 'llvm-nm'):
        stub = llvm_bin / tool
        stub.write_text('#!/bin/sh\nexit 0\n')
        stub.chmod(0o755)

    saved_path = os.environ.get('PATH', '')
    saved_prefix = os.environ.get('HOMEBREW_PREFIX')
    try:
        os.environ['PATH'] = str(keg / 'empty')          # nothing on PATH
        (keg / 'empty').mkdir()
        os.environ['HOMEBREW_PREFIX'] = str(keg)          # where the keg-only llvm lives
        # Hide brew so which() exercises the prefix fallback rather than a brew --prefix answer.
        def _no_brew(*args, **kwargs):
            raise FileNotFoundError('brew')
        saved_run = mbi.subprocess.run
        mbi.subprocess.run = _no_brew
        try:
            found = mbi.which('llvm-objcopy', 'aarch64-elf-objcopy', 'objcopy')
            check(found == str(llvm_bin / 'llvm-objcopy'),
                  f'keg-only llvm-objcopy is found off PATH (got {found})')
            found_nm = mbi.which('llvm-nm', 'aarch64-elf-nm', 'nm')
            check(found_nm == str(llvm_bin / 'llvm-nm'),
                  f'keg-only llvm-nm is found off PATH (got {found_nm})')
        finally:
            mbi.subprocess.run = saved_run
    finally:
        os.environ['PATH'] = saved_path
        if saved_prefix is None:
            os.environ.pop('HOMEBREW_PREFIX', None)
        else:
            os.environ['HOMEBREW_PREFIX'] = saved_prefix

if failures:
    print('\nFAILED')
    for line in failures:
        print('  ' + line)
    sys.exit(1)
print('\nthe image layout, read-back checks and tool lookup hold')
