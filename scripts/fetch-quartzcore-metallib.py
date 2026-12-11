#!/usr/bin/env python3
"""Put the unchanged QuartzCore default.metallib where the host cache checks read it.

check-quartzcore-turnip-cache-host.py drives the real QuartzCore shader cache over the original library and
refuses to run without it, at
.cache/firmware/target-volumes/os-mount/System/Library/Frameworks/QuartzCore.framework/default.metallib.
On the bring-up host that file is there because someone mounted the OS disk image of the target build by
hand; a CI run only fetches the components of the IPSW, so the mount is what is missing. This mounts the
same image read-only, copies that one file out and checks it against the pin before anything may read it.

The image is found by content, not by name. Every .dmg of the fetched build is tried in turn and a candidate
is accepted only when its digest is the pin: which member of an IPSW carries the root filesystem is a
property of the build, not of a file name, and the SystemOS cryptex has a /System of its own that must not
be mistaken for it. A copy that is there but does not match is a refusal rather than a warning - the checks
downstream compare this file against the same digest, and one that merely looks like the library would be
driven as if it were the original.

--ipsw-dir is out/ipsw/<build> of the unixnu checkout (which is also ROOT.parents[1] from the build tree);
--output is the path above, inside the device's firmware cache that the tree's .cache/firmware links to."""
import argparse
import hashlib
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# The pin the host cache checks compare against.
LIBRARY_SHA256 = '606f913adf520420f9b4bb666efb782a68c830f082f1e559e17b20d0d13adbc9'
# Where the volume keeps it: the framework directory of the base system, not of the cryptex.
RELATIVE = Path('System/Library/Frameworks/QuartzCore.framework/default.metallib')
# A whole disk, as opposed to a partition of one; detaching it detaches every volume it carries.
WHOLE_DISK = re.compile(r'/dev/disk\d+$')


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def attach(image):
    """Mount an image read-only: (devices, mount points) of everything it appeared as.

    Raises RuntimeError with hdiutil's own words when it cannot read the image at all, which is what the
    SystemOS member of an IPSW looks like once unixnu has decrypted it into a raw disk."""
    result = subprocess.run(['hdiutil', 'attach', '-readonly', '-nobrowse', '-noautoopen', '-noverify', '-plist', str(image)],
                            capture_output=True, text=True, timeout=1800)
    try:
        entities = plistlib.loads(result.stdout.encode()).get('system-entities', [])
    except Exception:
        entities = []
    devices = [entry['dev-entry'] for entry in entities if entry.get('dev-entry')]
    mounts = [Path(entry['mount-point']) for entry in entities if entry.get('mount-point')]
    if result.returncode:
        detach(devices, mounts)
        lines = (result.stderr.strip() or result.stdout.strip() or 'hdiutil attach failed').splitlines()
        raise RuntimeError(lines[-1])
    return devices, mounts


def detach(devices, mounts):
    """Unmount everything an attach produced: the whole disk if that answers, else its volumes, else by force."""
    whole, volumes = [d for d in devices if WHOLE_DISK.fullmatch(d)], [str(m) for m in mounts]
    for target in whole + volumes:
        detached = subprocess.run(['hdiutil', 'detach', target], capture_output=True, text=True, timeout=600)
        # Detaching the disk takes its volumes with it; anything else is the fallback after it refused.
        if detached.returncode == 0 and target in whole:
            return
    for target in reversed(whole):
        subprocess.run(['hdiutil', 'detach', '-force', target], capture_output=True, text=True, timeout=600)


def extract(image, scratch):
    """The library the image carries, or None when no volume of it holds the pinned file."""
    devices, mounts = attach(image)
    try:
        for mount in mounts:
            candidate = mount / RELATIVE
            if not candidate.is_file():
                continue
            copy = scratch / (hashlib.sha256(str(candidate).encode()).hexdigest()[:16])
            shutil.copyfile(candidate, copy)
            digest = sha(copy)
            if digest == LIBRARY_SHA256:
                return copy.read_bytes()
            print(f'{image.name}: {candidate} is not the pinned library ({digest}); ignored', flush=True)
        return None
    finally:
        detach(devices, mounts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--ipsw-dir', type=Path, required=True,
                        help='out/ipsw/<build>, where unixnu ipsw fetch put the components')
    parser.add_argument('--output', type=Path, required=True,
                        help='.cache/firmware/target-volumes/os-mount/.../QuartzCore.framework/default.metallib')
    args = parser.parse_args()

    # A run that restored the file from its own cache - or that already paid for the mount - is done here.
    if args.output.is_file() and sha(args.output) == LIBRARY_SHA256:
        print(f'{args.output} is already the pinned library ({LIBRARY_SHA256})')
        return 0
    if shutil.which('hdiutil') is None:
        raise SystemExit('hdiutil is not here: this reads the OS image the way the workstation mount does, on macOS')
    if not args.ipsw_dir.is_dir():
        raise SystemExit(f'{args.ipsw_dir} is not there; fetch the IPSW components first')
    images = sorted(p for p in args.ipsw_dir.iterdir() if p.is_file() and p.suffix == '.dmg')
    if not images:
        raise SystemExit(f'no disk image in {args.ipsw_dir}; fetch the OS component first')

    tried = []
    with tempfile.TemporaryDirectory(prefix='quartzcore-metallib-') as directory:
        scratch = Path(directory)
        for image in images:
            try:
                data = extract(image, scratch)
            except RuntimeError as error:
                tried.append(f'{image.name}: {error}')
                continue
            if data is None:
                tried.append(f'{image.name}: mounted, but no volume carries the pinned library')
                continue
            args.output.parent.mkdir(parents=True, exist_ok=True)
            # Written beside the target and renamed, so a run that is killed mid-copy never leaves a short
            # file that the checks would read as the pinned library.
            temporary = args.output.with_suffix('.partial')
            temporary.write_bytes(data)
            os.replace(temporary, args.output)
            print(f'{args.output}: {len(data)} bytes, sha256 {LIBRARY_SHA256}')
            return 0
    raise SystemExit('no fetched component carries the pinned QuartzCore default.metallib. Tried: ' + '; '.join(tried))


if __name__ == '__main__':
    sys.exit(main())
