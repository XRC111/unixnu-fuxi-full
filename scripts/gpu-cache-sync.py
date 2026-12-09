#!/usr/bin/env python3
"""Move the GPU build's inputs and products between the tree and a directory that survives the run.

A hosted macOS runner reclaims this job after roughly fifteen minutes, and the GPU chain - Mesa for two
targets, the host simulation that records the replay, the Rust bridge, the plugin - takes far longer than
that. A cache saved when the job ends never happens for a job that was killed, so the progress has to be
written out as it is made, between steps, and read back at the start of the next run.

Everything here is a directory the build writes into and reads from again:

  .cache/mesa-work                the pinned Mesa source with the recorded patches applied
  .cache/mesa-venv                meson and its Python dependencies
  .cache/mesa-tools               bison 3.8.2
  .cache/gpu-reference            the pinned metal2vulkan checkout
  build/mesa-tu                   host Turnip (what records the replay)
  build/mesa-tu-ios               tablet Turnip (what the plugin links)
  build/m2v-target                the bridge's cargo target directory
  build/adreno-metal-bridge       the bridge library
  build/turnip-darwin-host        plugin_smoke and the IOKit shim
  build/turnip-smoke              generated shader and replay headers
  build/turnip-replay             the recorded command stream
  build/adreno-metal-plugin       the plugin, its patch record and the owner trust bundle
  build/original-static-system-trust  the two unchanged Apple modules, bundled

Copied rather than symlinked: meson and python venv both refuse to build into a symlinked directory, and a
copy costs a minute where a failed configure costs the whole run.
"""
import argparse
import shutil
import sys
from pathlib import Path

DIRECTORIES = (
    '.cache/mesa-work',
    '.cache/mesa-venv',
    '.cache/mesa-tools',
    '.cache/gpu-reference',
    'build/mesa-tu',
    'build/mesa-tu-ios',
    'build/m2v-target',
    'build/adreno-metal-bridge',
    'build/turnip-darwin-host',
    'build/turnip-smoke',
    'build/turnip-replay',
    'build/adreno-metal-plugin',
    'build/original-static-system-trust',
)


def log(message):
    print('gpu-cache-sync: ' + message, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('restore', 'save'))
    parser.add_argument('--tree', type=Path, required=True)
    parser.add_argument('--cache', type=Path, required=True)
    args = parser.parse_args()

    tree, cache = args.tree.resolve(), args.cache.resolve()
    moved = 0
    for name in DIRECTORIES:
        source = cache / name if args.action == 'restore' else tree / name
        target = tree / name if args.action == 'restore' else cache / name
        if not source.is_dir():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target, symlinks=True)
        moved += 1
    log(f'{args.action}: {moved} of {len(DIRECTORIES)} directories')
    return 0


if __name__ == '__main__':
    sys.exit(main())
