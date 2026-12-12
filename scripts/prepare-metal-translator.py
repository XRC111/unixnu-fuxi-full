#!/usr/bin/env python3
"""Put the pinned metal2vulkan source where build-adreno-metal-bridge.py reads it.

The bridge is a Rust static library linking the translator at .cache/gpu-reference/metal2vulkan, and that
checkout is workstation state like the Mesa one: a clean clone of this repository has no .cache at all.
Unlike Mesa, nothing is patched here - build-adreno-metal-bridge.py applies the recorded patches itself and
checks the tree against each prefix of the patch sequence, so a source tree that already carries them would
be rejected. That makes an un-patched checkout the contract, and the cache hands back the patched tree the
previous bridge build left behind, so this fetches the pinned revision, reverts whatever the cache carried,
and confirms the result is the one the pins describe.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path


def log(message):
    print('prepare-metal-translator: ' + message, flush=True)


def run(command, cwd=None):
    result = subprocess.run([str(c) for c in command], cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit('prepare-metal-translator: ' + ' '.join(str(c) for c in command) +
                         f' failed ({result.returncode})\n' + (result.stderr or result.stdout)[-1500:])
    return result.stdout


def clear(path: Path):
    """Empty the directory a cache symlink points at, or remove a real one.

    The tree's .cache entries are symlinks into the CI cache. rmtree on the link itself raises, and unlinking
    it would leave the stale content in the cache - which is exactly what this call is here to discard.
    """
    if path.is_symlink():
        target = path.resolve()
        if target.is_dir():
            shutil.rmtree(target)
            target.mkdir(parents=True, exist_ok=True)
        else:
            path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def head(source):
    if not (source / '.git').exists():
        return None
    result = subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'],
                            capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def fetch(tree, pin):
    source = tree / '.cache/gpu-reference/metal2vulkan'
    commit = pin['commit']
    if head(source) == commit:
        log(f'translator source already at {commit[:12]}')
        return source

    if source.exists() or source.is_symlink():
        log('dropping the cached translator checkout for a different pin')
        clear(source)
    source.parent.mkdir(parents=True, exist_ok=True)

    log(f'fetching {commit[:12]} from {pin["repository"]}')
    # git init + fetch --depth 1 <sha>: a shallow clone of the branch would take its tip, and the pin is a
    # specific commit on it. GitHub answers a reachable sha; the full clone below is the fallback.
    try:
        run(['git', 'init', '-q', str(source)])
        run(['git', '-C', source, 'remote', 'add', 'origin', pin['repository']])
        run(['git', '-C', source, 'fetch', '--depth', '1', 'origin', commit])
        run(['git', '-C', source, 'checkout', '-q', '--detach', 'FETCH_HEAD'])
    except SystemExit as shallow:
        log('shallow fetch did not answer; falling back to a full clone')
        clear(source)
        try:
            run(['git', 'clone', '--filter=blob:none', pin['repository'], str(source)])
            run(['git', '-C', source, 'checkout', '-q', '--detach', commit])
        except SystemExit:
            raise shallow
    if head(source) != commit:
        raise SystemExit(f'prepare-metal-translator: the checkout is at {head(source)}, not {commit}')
    log(f'translator source at {commit[:12]}')
    return source


def restore(source):
    """Put the checkout back to the pinned revision, keeping ignored build output.

    The bridge build applies its recorded patch series in place, into this same checkout, and never reverts
    it: build-adreno-metal-bridge.py ends by checking the tree against the last patch state, not by undoing
    anything. gpu-cache-sync.py then saves that tree, so the next run restores a source that already carries
    the patches - and this script's `head(source) == commit` shortcut waves it through. Patch 0014 edits
    crates/metal2vulkan/src/device/policy.rs, so the pinned digest of that file catches it, but only after
    the fact, as a failure that reads like a bad pin rather than a stale cache.

    A tree that equals HEAD again is exactly the empty prefix of the patch series, which is the state the
    bridge's prefix check accepts. `clean -d` keeps `**/target/`: it is ignored, so the warm cargo output
    survives while the files the patches added are discarded.
    """
    dirty = run(['git', '-C', source, 'status', '--porcelain'])
    if not dirty.strip():
        return 0
    changed = len(dirty.splitlines())
    run(['git', '-C', source, 'reset', '--hard', '--quiet', 'HEAD'])
    run(['git', '-C', source, 'clean', '--quiet', '-d', '-f'])
    log(f'discarded {changed} modified or untracked path(s) a previous bridge build left in the cache')
    return changed


def verify_files(source, pin):
    """The pins record the digest of a few files: a proxy for "this is the tree the patches were written
    against", which costs one fetch rather than the whole history."""
    for name, want in pin.get('files', {}).items():
        path = source / name
        if not path.is_file():
            raise SystemExit(f'prepare-metal-translator: {name} is missing from the translator source')
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        if got != want:
            raise SystemExit(f'prepare-metal-translator: {name} hashes to {got}, not the pinned {want}')
    log(f'translator source matches {len(pin.get("files", {}))} pinned file digests')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tree', type=Path, required=True,
                        help='the assembled unixnu tree, which holds scripts/data')
    args = parser.parse_args()

    tree = args.tree.resolve()
    pin_path = tree / 'scripts/data/gpu-metal-vulkan-inputs.json'
    if not pin_path.is_file():
        raise SystemExit(f'prepare-metal-translator: {pin_path} is missing; --tree is not an assembled tree')
    pin = json.loads(pin_path.read_text())['translator']

    source = fetch(tree, pin)
    restore(source)
    verify_files(source, pin)
    log('translator input ready')
    return 0


if __name__ == '__main__':
    sys.exit(main())
