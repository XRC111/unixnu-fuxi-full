#!/usr/bin/env python3
"""Assemble the original static/System trust bundle out of the IPSW components a CI run fetched.

The tree's scripts/build-original-system-trust.py reads the two modules out of the whole restore image at
refer/*.ipsw. A CI run does not carry that image - it is 8 GiB and unixnu only fetches the components it
needs - so this reads the components instead and produces the same bytes.

The modules are found by their pinned digests rather than by file name, because the name depends on where
the restore image keeps them and that is not something to hard-code. Both travel wrapped in an IM4P - the
Static one is 59519 bytes on disk and 59496 unwrapped, which is 24 + 2478 * 24 for a version-2 module - so
each candidate is tried raw and unwrapped, and both digests are reported when neither answers.

The bundle layout is the one the tree's script writes: u32 count, then the offset of each module, then the
modules. Two unchanged Apple modules in, the identical 7416ca4f... bundle out - which is what
make-owner-trust-bundle.py refuses to proceed without.
"""
import argparse
import hashlib
import struct
import sys
from pathlib import Path

# The two original trust modules and the bundle they make, as recorded in board.toml and checked by
# scripts/make-owner-trust-bundle.py.
STATIC_SHA256 = 'da88460e6e513438d5307e5c526f76497a74754476a24da29f239f0c90120fc2'
SYSTEM_SHA256 = 'd121ba89167e03aafd00fa687c30cd8ebc4ccafd10c1408adb2ba3de12403651'
BUNDLE_SHA256 = '7416ca4f8377146626bb284e2133c76bee6cb4e3ee0af5d648b186235a7323a7'


def der(data: bytes, at: int):
    """One DER element: tag, payload, and the offset just past it."""
    if at + 2 > len(data):
        raise ValueError('truncated DER')
    tag, size = data[at:at + 2]
    at += 2
    if size & 128:
        count = size & 127
        if not 0 < count <= 4 or at + count > len(data):
            raise ValueError('invalid DER length')
        size = int.from_bytes(data[at:at + count], 'big')
        at += count
    if at + size > len(data):
        raise ValueError('DER exceeds the input')
    return tag, data[at:at + size], at + size


def im4p_payload(blob: bytes):
    """The payload of an IM4P container, or None when the data is not one."""
    try:
        tag, sequence, end = der(blob, 0)
    except ValueError:
        return None
    if tag != 0x30 or end != len(blob):
        return None
    fields, cursor = [], 0
    while cursor < len(sequence):
        try:
            kind, data, cursor = der(sequence, cursor)
        except ValueError:
            return None
        fields.append((kind, data))
    # An IM4P is a SEQUENCE of three IA5Strings ("IM4P", type, description) and an OCTET STRING payload.
    if [kind for kind, _ in fields] != [0x16, 0x16, 0x16, 0x04] or fields[0][1] != b'IM4P':
        return None
    return fields[3][1]


def complete(module: bytes) -> bool:
    """A version-2 trust module: u32 version, 16-byte uuid, u32 entry count, 24 bytes per entry."""
    if len(module) < 24 or struct.unpack_from('<I', module)[0] != 2:
        return False
    return len(module) == 24 + struct.unpack_from('<I', module, 20)[0] * 24


def forms(blob: bytes):
    """The module candidates a fetched file can hold: itself, and its IM4P payload when it is one."""
    yield blob
    payload = im4p_payload(blob)
    if payload is not None:
        yield payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--ipsw-dir', type=Path, required=True,
                        help='out/ipsw/<build>, where unixnu ipsw fetch put the components')
    parser.add_argument('--output', type=Path, required=True,
                        help='build/original-static-system-trust/original-static-system.bundle to write')
    args = parser.parse_args()

    if not args.ipsw_dir.is_dir():
        raise SystemExit(f'{args.ipsw_dir} is not there; fetch the IPSW components first')

    static = system = None
    seen = []
    for path in sorted(args.ipsw_dir.iterdir()):
        if not path.is_file():
            continue
        blob = path.read_bytes()
        line = [f'{path.name} ({len(blob)} bytes)']
        for form in forms(blob):
            digest = hashlib.sha256(form).hexdigest()
            if len(form) != len(blob):
                line.append(f'payload {len(form)} bytes {digest}')
            if static is None and digest == STATIC_SHA256:
                static = form
            elif system is None and digest == SYSTEM_SHA256:
                system = form
        seen.append(' -> '.join(line))

    missing = [name for name, found in (('static', static), ('system', system)) if found is None]
    if missing:
        raise SystemExit('no fetched component carries the original ' + ' and '.join(missing) +
                         ' trust module. Components looked at: ' + (', '.join(seen) or 'none'))

    for name, module in (('static', static), ('system', system)):
        if not complete(module):
            raise SystemExit(f'the original {name} trust module is not a complete version-2 module')

    bundle = struct.pack('<3I', 2, 12, 12 + len(static)) + static + system
    # The whole point is that these bytes are the unchanged target input: if the digest does not match, the
    # modules above are not the ones the payload expects, and a bundle that merely looks plausible would be
    # trusted into the boot image.
    if hashlib.sha256(bundle).hexdigest() != BUNDLE_SHA256:
        raise SystemExit('the assembled bundle is not the unchanged target input '
                         f'({hashlib.sha256(bundle).hexdigest()})')

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(bundle)
    print(f'{args.output}: {len(bundle)} bytes, sha256 {BUNDLE_SHA256}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
