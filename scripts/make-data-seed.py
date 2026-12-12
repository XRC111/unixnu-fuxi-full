#!/usr/bin/env python3
"""Make an empty APFS Data container for the payload's Data seed.

The payload needs a Data disk, and the upstream path assumes one already exists: seed-data-grow.py grows a
container with `diskutil apfs resizeContainer`, which needs a container to grow, and the only seed this
repository ever had was the restore ramdisk, which is not the Data volume. This produces the base.

Two hosts, because the tools differ:

  macOS (default)   `hdiutil create -fs APFS` formats a fresh container in one step, then `hdiutil convert
                    -format UDRO` writes the plain bytes out. Nothing is mounted, so no volume is
                    disturbed.
  Linux (--mkapfs)  `mkapfs` from apfsprogs creates the container at the exact size. It needs
                    <linux/fs.h>, so it is a Linux-only option.

The packed seed keeps only nonzero pages, so an empty container of many GiB travels small; that is also
why it fits the 256 MiB DBRDISK1 limit DarwinBoot accepts.

Usage:
    python3 make-data-seed.py --gib 21 --output data.dbr [--report FILE] [--keep-raw FILE]
    python3 make-data-seed.py --gib 21 --output data.dbr --mkapfs
"""
import argparse
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

GIB = 1024 ** 3
MIB = 1024 ** 2
PAGE = 4096
LABEL = 'Data'
HERE = Path(__file__).resolve().parent

# APFS object types and offsets this script writes into. apfs_superblock_t starts with obj_phys_t, so
# o_cksum is at 0, o_type at 0x18 and the APSB magic at 0x20. apfs_vol_uuid is at 0xF0, right after
# apfs_total_blocks_freed (see apfs_superblock in apfsprogs' include/apfs/raw.h, and 0x108, where this
# script used to write it, is apfs_fs_flags followed by apfs_formatted_by). o_type keeps the object type
# in its low 16 bits and flags above them, and a volume superblock's type is OBJECT_TYPE_FS (0x0d).
OBJECT_TYPE_FS = 0x0000000D
OBJECT_TYPE_MASK = 0x0000FFFF
VOLUME_MAGIC_AT = 0x20
VOLUME_TYPE_AT = 0x18
VOLUME_UUID_AT = 0xF0
# apfs_fs_flags: UNENCRYPTED | ONEKEY | SPILLEDOVER | RUN_SPILLOVER_CLEANER | ALWAYS_CHECK_EXTENTREF. A
# fresh volume only ever sets these, so a bit outside them means the object layout moved and the field
# this script calls the UUID is not the UUID any more -- stop rather than seal a superblock the kernel
# will refuse to mount.
VOLUME_FLAGS_AT = 0x108
VOLUME_FLAGS_KNOWN = 0x1F
VOLUME_NAME_AT = 0x2C0


def fletcher64(data: bytes) -> int:
    """The checksum APFS seals an object with.

    APFS uses the nvdimm form of Fletcher-64: sum1/sum2 accumulate over the block's 32-bit words without
    intermediate reduction, and the two halves of the result are the complements that make those sums wrap
    to 0xFFFFFFFF (apfsprogs' lib/checksum.c reimplements it the same way, and apfsck compares against it).
    The naive (sum2 << 32) | sum1 with a modulo after every word is a different checksum -- it agrees on
    the high half and differs in the low half, so every block sealed with it reads as "bad checksum".
    """
    sum1 = sum2 = 0
    for word in struct.unpack(f'<{len(data) // 4}I', data):
        sum1 += word
        sum2 += sum1
    c1 = 0xFFFFFFFF - (sum1 + sum2) % 0xFFFFFFFF
    c2 = 0xFFFFFFFF - (sum1 + c1) % 0xFFFFFFFF
    return (c2 << 32) | c1


def patch_volume_uuid(image: Path, volume_uuid: str) -> int:
    """Write the volume UUID into every APFS volume superblock and re-seal each block.

    newfs_apfs used to take -u for this and macOS 26 dropped it (the option was never in its man page).
    The kernel finds the Data volume by UUID, so the value still has to be there. Each superblock is
    patched and its o_cksum recomputed over the bytes after the checksum field, which is what APFS
    covers (apfsck: fletcher64(obj + 8, size - 8)), and every copy is written because a container can
    carry more than one.
    """
    want = uuid.UUID(volume_uuid).bytes
    patched = 0
    seen = 0
    with image.open('r+b') as handle:
        offset, length = 0, image.stat().st_size
        while offset < length:
            handle.seek(offset)
            data = bytearray(handle.read(16 * MIB))
            if not data:
                break
            changed = False
            for rel in range(0, len(data) - PAGE + 1, PAGE):
                if data[rel + VOLUME_MAGIC_AT:rel + VOLUME_MAGIC_AT + 4] != b'APSB':
                    continue
                seen += 1
                if struct.unpack_from('<I', data, rel + VOLUME_TYPE_AT)[0] & OBJECT_TYPE_MASK != OBJECT_TYPE_FS:
                    continue
                flags = struct.unpack_from('<Q', data, rel + VOLUME_FLAGS_AT)[0]
                if flags & ~VOLUME_FLAGS_KNOWN:
                    raise SystemExit(
                        f'the volume superblock at {offset + rel:#x} has fs_flags {flags:#x}, past the known '
                        f'{VOLUME_FLAGS_KNOWN:#x} bits: the object layout moved, so {VOLUME_UUID_AT:#x} is no '
                        f'longer apfs_vol_uuid and writing there would corrupt the volume')
                name = bytes(data[rel + VOLUME_NAME_AT:rel + VOLUME_NAME_AT + 32]).split(b'\x00')[0]
                print('volume "%s" at %#x, fs_flags %#x'
                      % (name.decode('utf-8', 'replace'), offset + rel, flags), flush=True)
                data[rel + VOLUME_UUID_AT:rel + VOLUME_UUID_AT + 16] = want
                struct.pack_into('<Q', data, rel, 0)
                struct.pack_into('<Q', data, rel, fletcher64(bytes(data[rel + 8:rel + PAGE])))
                patched += 1
                changed = True
            if changed:
                handle.seek(offset)
                handle.write(data)
            offset += len(data)
    if not patched:
        # Say what the scan actually saw: no magic at all means the image is not what this expects, while
        # magic without the FS type means the object layout moved under it.
        raise SystemExit(f'no APFS volume superblock to carry the UUID ({seen} APSB object(s) scanned, '
                         f'none with OBJECT_TYPE_FS)')

    # Read the image back instead of trusting the write: a UUID that did not land would only show up when
    # the device cannot find the volume it is supposed to mount.
    confirmed = 0
    with image.open('rb') as handle:
        offset, length = 0, image.stat().st_size
        while offset < length:
            handle.seek(offset)
            data = handle.read(16 * MIB)
            if not data:
                break
            for rel in range(0, len(data) - PAGE + 1, PAGE):
                if (data[rel + VOLUME_MAGIC_AT:rel + VOLUME_MAGIC_AT + 4] == b'APSB'
                        and data[rel + VOLUME_UUID_AT:rel + VOLUME_UUID_AT + 16] == want):
                    confirmed += 1
            offset += len(data)
    if patched != confirmed:
        raise SystemExit(f'{patched} volume superblock(s) patched, {confirmed} read back with the UUID')
    return patched


def load_packer():
    """Use the repository's own packer, so the seed is the DBRDISK1 form the payload already ships."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('pack_data_ramdisk', HERE / 'pack-data-ramdisk.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(*command, ok_codes=(0,)):
    # Echo the command first: when a build fails on the runner the log is the only evidence, and the
    # previous failure reported only "hdiutil failed" without saying which invocation.
    print('+', ' '.join(str(x) for x in command), flush=True)
    result = subprocess.run([str(x) for x in command], capture_output=True, text=True)
    if result.returncode not in ok_codes:
        raise SystemExit(f'{command[0]} failed ({result.returncode}):\n'
                         f'  command: {" ".join(str(x) for x in command)}\n'
                         f'  stdout: {result.stdout.strip()}\n'
                         f'  stderr: {result.stderr.strip()}')
    if result.stdout.strip():
        print(result.stdout.strip(), flush=True)
    return result.stdout


def tool_path(name: str) -> str:
    """Resolve a system tool by PATH, then by the directories macOS keeps them in.

    shutil.which alone is not enough on a runner: newfs_apfs lives in /sbin, and a step that assigns PATH
    without it (the Homebrew prepend here does exactly that) makes a present tool look absent.
    """
    found = shutil.which(name)
    if found:
        return found
    for directory in ('/sbin', '/usr/sbin', '/bin', '/usr/bin'):
        candidate = Path(directory) / name
        if candidate.is_file():
            return str(candidate)
    raise SystemExit(f'{name} not found in PATH or /sbin, /usr/sbin, /bin, /usr/bin')


def make_with_hdiutil(raw: Path, size: int, volume_uuid: str) -> str:
    """Format a fresh APFS container and read its bytes back. Returns how it was made."""
    hdiutil = tool_path('hdiutil')
    # newfs_apfs is the formatter this sequence drives. Naming it here beats a bare "command not found"
    # from a subprocess three steps later, which the log would attribute to hdiutil.
    newfs = tool_path('newfs_apfs')
    dd = tool_path('dd')

    # Step 1: an empty read/write UDIF image, no filesystem yet. -format already implies UDIF, and hdiutil
    # refuses "-format and -type cannot both be specified", which is what the second attempt failed on.
    #
    # hdiutil on macOS 26 rejects a bare size-only create with "-format requires -srcfolder or -srcdevice",
    # so the empty image is made from an empty directory: -format still selects UDRW, and the size still
    # decides the image length. Both the old and the new hdiutil accept this form.
    image = raw.with_suffix('.dmg')
    empty_source = raw.parent / 'empty-source'
    empty_source.mkdir(parents=True, exist_ok=True)
    run(hdiutil, 'create', '-size', f'{size // MIB}m', '-format', 'UDRW', '-layout', 'NONE', '-ov',
        '-srcfolder', str(empty_source), str(image))

    # Step 2: attach it, write the APFS container onto it, detach. newfs_apfs is hdiutil's own formatter and
    # produces exactly what the kernel and mount_apfs expect.
    attached = run(hdiutil, 'attach', '-nomount', '-nobrowse', '-noverify', str(image))
    device = None
    for line in attached.split('\n'):
        match = re.match(r'(/dev/disk\d+)', line.strip())
        if match:
            device = match.group(1)
            break
    if not device:
        raise SystemExit(f'hdiutil attach did not name a device:\n{attached}')

    try:
        # Format the whole device, pinning the volume UUID the kernel will look for. APFS is
        # case-insensitive by default, which is what a Data volume is. newfs_apfs used to take -u for the
        # UUID, but that option was never in its man page and macOS 26 removed it: there the volume is
        # formatted without it and the UUID is written into the superblock afterwards.
        formatted = subprocess.run([str(newfs), '-v', LABEL, '-u', str(volume_uuid), str(device)],
                                   capture_output=True, text=True)
        if formatted.returncode == 0:
            print('+', newfs, '-v', LABEL, '-u', volume_uuid, device, flush=True)
            write_uuid = False
        elif 'unknown option' in formatted.stderr and '-u' in formatted.stderr:
            print('+', newfs, '-v', LABEL, device,
                  '   (this newfs_apfs has no -u; the UUID is written into the superblock below)', flush=True)
            run(newfs, '-v', LABEL, device)
            write_uuid = True
        else:
            raise SystemExit(f'{newfs} failed ({formatted.returncode}):\n'
                             f'  command: {newfs} -v {LABEL} -u {volume_uuid} {device}\n'
                             f'  stderr: {formatted.stderr.strip()}')
        # Read the bytes back through the raw character device. The size is the whole container, so a dd of
        # the device yields exactly `size` bytes; a timing out dd is a real failure, not a partial success.
        # sync first: newfs_apfs has just written this, and the raw read should not race its flush.
        subprocess.run(['sync'], capture_output=True)
        source = '/dev/r' + device.split('/')[-1]
        result = subprocess.run(
            [dd, f'if={source}', f'of={raw}', f'bs={MIB}', f'count={size // MIB}'],
            capture_output=True, text=True)
        if result.returncode:
            raise SystemExit(f'dd from {source} failed ({result.returncode}):\n{result.stderr}')
    finally:
        subprocess.run([hdiutil, 'detach', device, '-force'], capture_output=True)

    if raw.stat().st_size != size:
        raise SystemExit(f'the raw copy is {raw.stat().st_size} bytes, not the {size} requested')
    if write_uuid:
        count = patch_volume_uuid(raw, volume_uuid)
        if not count:
            raise SystemExit('no APFS volume superblock was found to carry the volume UUID')
        print(f'wrote the volume UUID into {count} APFS volume superblock(s)', flush=True)
    return 'hdiutil'


def make_with_mkapfs(raw: Path, size: int, volume_uuid: str, container_uuid: str) -> str:
    mkapfs = shutil.which('mkapfs')
    if not mkapfs:
        raise SystemExit('mkapfs not found: apt install apfsprogs, or build linux-apfs/apfsprogs')
    with raw.open('wb') as handle:
        handle.truncate(size)
    run(mkapfs, '-L', LABEL, '-U', container_uuid, '-u', volume_uuid, str(raw))
    return 'mkapfs'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--gib', type=int, required=True, help='container size, which becomes the Data disk size')
    parser.add_argument('--output', type=Path, required=True, help='packed DBRDISK1 seed to write')
    parser.add_argument('--report', type=Path)
    parser.add_argument('--keep-raw', type=Path, help='also keep the raw container for inspection')
    parser.add_argument('--mkapfs', action='store_true', help='use apfsprogs mkapfs (Linux only)')
    parser.add_argument('--volume-uuid', default=None)
    args = parser.parse_args()

    if args.output.exists():
        sys.exit(f'refuse to overwrite {args.output}')

    size = args.gib * GIB
    if size % PAGE:
        sys.exit('the container size must be a whole number of pages')
    if size > 1024 * GIB:
        sys.exit('the kernel accepts at most 1 TiB of Data')
    # Deriving the UUIDs from the size keeps builds reproducible: the same size yields the same recorded
    # identity, and a size change yields a different volume, which is what restarts the Data store.
    volume_uuid = args.volume_uuid or str(uuid.uuid5(uuid.NAMESPACE_OID, f'fuxi-data-{args.gib}GiB')).upper()
    container_uuid = str(uuid.uuid5(uuid.NAMESPACE_OID, f'fuxi-data-container-{args.gib}GiB')).upper()

    with tempfile.TemporaryDirectory(prefix='fuxi-data-') as td:
        raw = Path(td) / 'data.raw'
        if args.mkapfs:
            method = make_with_mkapfs(raw, size, volume_uuid, container_uuid)
        else:
            method = make_with_hdiutil(raw, size, volume_uuid)

        data = raw.read_bytes()
        if data[32:36] != b'NXSB':
            sys.exit('the container does not start with an APFS NXSB superblock at offset 32')
        packer = load_packer()
        packed, extents = packer.pack(data)
        packer.check(packed, len(data))

        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(packed)
        if args.keep_raw:
            args.keep_raw.parent.mkdir(parents=True, exist_ok=True)
            args.keep_raw.write_bytes(data)

        report = {
            'gib': args.gib,
            'logical_bytes': size,
            'container_uuid': container_uuid,
            'volume_uuid': volume_uuid,
            'label': LABEL,
            'method': method,
            'packed_bytes': len(packed),
            'packed_sha256': hashlib.sha256(packed).hexdigest(),
            'extents': extents,
        }
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report, indent=2))
        print(f'seed {args.gib} GiB -> {len(packed)} bytes ({extents} extents)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
