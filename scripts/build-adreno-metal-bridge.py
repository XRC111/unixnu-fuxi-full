#!/usr/bin/env python3
"""Build the native Metal bridge (drivers/AdrenoMetal/bridge/NativeMetalBridge.rs): the pinned metal2vulkan runtime behind a C ABI, as a static library.

--target ios (default) cross-builds for arm64-apple-ios17.0, --target ios27 for arm64e-apple-ios27.0 and --target macos27 for arm64e-apple-macos27.0 (nightly, std built from source), --target host for the macOS host simulation. The runtime's own example library
(runtime_examples.ll) and its function-constant fixture are assembled to AIR with llvm-as and embedded for the self-tests. Only generated build files hold local paths; nothing here
is committed. Output: build/adreno-metal-bridge/<target>/libadreno_metal_bridge.a"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PIN = json.loads((ROOT / 'scripts/data/gpu-metal-vulkan-inputs.json').read_text())['translator']['commit']
SOURCE = ROOT / '.cache/gpu-reference/metal2vulkan'
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--target', choices=['ios', 'ios27', 'macos27', 'ios17e', 'host'], default='ios')
parser.add_argument('--manifest-only', action='store_true',
                    help='write build/adreno-metal-bridge/Cargo.toml (patched source, fixtures) and stop before cargo, for `cargo fetch`')
args = parser.parse_args()
if not (SOURCE / '.unixnu-tarball-commit').exists():
    if subprocess.check_output(['git', '-C', str(SOURCE), 'rev-parse', 'HEAD'], text=True).strip() != PIN:
        raise SystemExit('Translator revision differs from the qualified source pin')
else:
    # A GitHub tarball of the pin (fuxi: the build host has no network to clone): the marker names the commit and the
    # pinned file hashes must match.
    import hashlib
    marker = SOURCE / '.unixnu-tarball-commit'
    if not marker.exists() or marker.read_text().strip() != PIN:
        raise SystemExit('Translator tarball differs from the qualified source pin')
    for rel, digest in json.loads((ROOT / 'scripts/data/gpu-metal-vulkan-inputs.json').read_text())['translator'].get('files', {}).items():
        # The committed tarball (HEAD), not the working tree, which carries the recorded patches after a build.
        if hashlib.sha256(subprocess.check_output(['git', '-C', str(SOURCE), 'show', 'HEAD:' + rel])).hexdigest() != digest:
            raise SystemExit(f'Translator tarball file {rel} differs from the pin')
def recorded(name):
    """The patch the pinned driver records under `name`, or a diagnosis instead of a bare git failure.

    The series below is the one drivers/AdrenoMetal ships at the revision UniXNU pins (a0f0287). A patch this
    file names and the driver does not ship means the two have drifted apart - the driver pin moved back, or
    this list was written against a later driver - and the build must say so rather than fail inside `git apply`
    with 'can't open patch' and a traceback three frames deep."""
    patch = ROOT / 'drivers/AdrenoMetal/bridge/patches' / name
    if not patch.is_file():
        raise SystemExit(f'Bridge patch {name} is not in the pinned driver (drivers/AdrenoMetal/bridge/patches); '
                         'the recorded series and the driver revision have drifted apart')
    return patch


# The pinned driver's own recorded series, in order: each stacks on the source the ones before it leave. This is
# the list the driver was qualified with, and the one the pinned translator (624bab39) compiles against.
#
# A later driver consolidates most of it differently - 0032 (a cache hit that stops refreshing access times once
# the platform refuses it), 0040 (the board's runtime: priming, in-place host-page textures, the room thread,
# memory census, the stage trace, YCbCr planes) and 0041 (compiles on the asking thread). Those are not usable
# at this pin: they only ship with a later AdrenoMetal, 0040 is written against translator development
# 555b13d5 while this pin is 624bab39, and 0032 reads the refused-touch answer 0040 gives `touch` (here it
# returns `()`), so it would apply and then not compile. Taking them means re-pinning the driver and the
# translator together; until then the qualified series is what this tree builds.
PATCHES = [recorded(name) for name in [
    '0001-optional-constant-output-members.patch', '0002-resource-wait-storage-dependencies.patch',
    # The priming cache of device entry points, and the system shader cache layer over it.
    '0003-cache-device-entry-point-priming.patch', '0004-fold-constant-global-field-loads.patch',
    # A draw whose pipeline the driver refused binds nothing (int-170: tu_CmdBindPipeline in the render server).
    '0005-skip-draws-without-a-pipeline.patch',
    # A batch's barrier globals on the stack, and the neutral resources' maps by the runtime's key hash.
    '0006-batch-barriers-and-key-hash-neutral-maps.patch',
    # From the DroidVM board's translator patches: a cache directory a sandboxed process may not write, llvm.bitreverse, a patch
    # function with no control points, and Core Image kernel libraries (file_type 1) loaded as Metal loads them.
    '0007-optional-shader-cache-directory.patch', '0008-llvm-bitreverse.patch', '0009-patch-with-no-control-points.patch',
    '0010-core-image-kernel-libraries.patch',
    # A two-plane surface's shadow starts as its memory lies; the Astronomy wallpaper's extended-range sRGB blends take the rounded
    # model; pooled blocks start at 4 MiB and grow (the render server alone held 1 GiB of wired memory).
    '0011-two-plane-shadow-as-memory-lies.patch', '0012-srgb-extended-range-blend-rounded-model.patch',
    '0013-growing-memory-blocks.patch',
    # HostPageTexturePolicy::InPlaceWrites: textures over surfaces and padded buffers are images over their bytes, rendered and written
    # too, where their tile stores stay within their rows, instead of shadows copied in and out every pass.
    '0014-in-place-written-textures.patch', '0015-in-place-written-host-page-textures.patch',
    # Device::refuse_rebinds: no call logs or per-command holds of no-copy buffers, which only a rebind or a detach reads.
    '0016-refuse-rebinds.patch',
    # A heap texture's own-device answer rounded up to a multiple of its alignment, as Metal's answers are: a heap sized as the sum of
    # its textures' answers then holds them (iconservicesagent's Core Image heaps ran out: OutOfMemory(Heap)).
    '0017-heap-texture-size-a-multiple-of-its-alignment.patch',
    # The runtime's live device memory in bytes by kind, and the call stacks that allocated 4 MiB or more of it.
    '0018-memory-census-bytes.patch', '0019-allocation-sites.patch',
    # A written texture over host pages stays in place at any size, and a dedicated block of images whose image went stays spare for the
    # next one of its pool.
    '0020-written-host-page-textures-in-place-at-any-size.patch', '0021-spare-image-blocks-and-room-keeper.patch',
    # The stage trace with its diagnostics switch and latency stages.
    '0022-command-buffer-stage-trace.patch',
    # The completion and compile threads' quality-of-service classes on iOS too, and the submit steps after them.
    '0023-quality-of-service-on-ios.patch', '0024-diagnostics-switch-and-submit-steps.patch']]


def git_tree(*steps):
    # The source tree a scratch index holds after HEAD and the given commands, without touching the source's own index.
    index = ROOT / 'build/adreno-metal-bridge-index'
    env = dict(os.environ, GIT_INDEX_FILE=str(index))
    subprocess.run(['git', '-C', str(SOURCE), 'read-tree', 'HEAD'], env=env, check=True)
    for step in steps:
        subprocess.run(['git', '-C', str(SOURCE)] + step, env=env, check=True)
    tree = subprocess.check_output(['git', '-C', str(SOURCE), 'write-tree'], env=env, text=True).strip()
    index.unlink()
    return tree


# The tree after each prefix of the recorded patches; the source must be one of them.
states = [git_tree(*[['apply', '--cached', str(patch)] for patch in PATCHES[:count]]) for count in range(len(PATCHES) + 1)]
current = git_tree(['add', '-A'])
if current not in states:
    raise SystemExit('Translator source differs from the pinned revision plus its recorded patches')
for patch in PATCHES[states.index(current):]:
    subprocess.run(['git', '-C', str(SOURCE), 'apply', str(patch)], check=True)
if git_tree(['add', '-A']) != states[-1]:
    raise SystemExit('Translator patch result differs from its exact recorded source')
out = ROOT / 'build/adreno-metal-bridge'
out.mkdir(parents=True, exist_ok=True)
llvm_as = next((p for p in ['/opt/homebrew/opt/llvm/bin/llvm-as', shutil.which('llvm-as') or ''] if p and Path(p).exists()), None)
if not llvm_as:
    raise SystemExit('llvm-as (LLVM 21 or newer) is required to assemble the fixture')
def assemble_fixture(source, target):
    # Preserve an unchanged include_bytes input so a frontend relink keeps its Rust archive.
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix='.air', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        subprocess.run([llvm_as, '-o', temporary, source], check=True)
        if not target.is_file() or temporary.read_bytes() != target.read_bytes():
            os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)

air = out / 'runtime_examples.air'
assemble_fixture(SOURCE / 'crates/metal2vulkan-validation/fixtures/public/examples/runtime_examples.ll', air)
fc_air = out / 'function_constant.air'
assemble_fixture(SOURCE / 'crates/metal2vulkan-validation/fixtures/public/kernel_function_constant_gate_fold.ll', fc_air)
# The GPU scanout's half-float conversion kernel (GpuScanoutPresenter.h), hand-written AIR.
scanout_air = out / 'scanout_convert.air'
assemble_fixture(ROOT / 'drivers/AdrenoMetal/shaders/scanout_convert.ll', scanout_air)
manifest = out / 'Cargo.toml'
manifest.write_text('\n'.join([
    '[package]', 'name = "adreno-metal-bridge"', 'version = "0.1.0"', 'edition = "2024"', 'rust-version = "1.98"', '[workspace]',
    '[lib]', 'crate-type = ["staticlib"]', 'path = ' + json.dumps(str(ROOT / 'drivers/AdrenoMetal/bridge/NativeMetalBridge.rs')),
    '[dependencies]',
    'metal2vulkan = { path = ' + json.dumps(str(SOURCE / 'crates/metal2vulkan')) + ', features = ["ash"] }',
    'metal2vulkan-runtime = { path = ' + json.dumps(str(SOURCE / 'crates/metal2vulkan-runtime')) + ' }',
    'libc = "0.2"',
    # The runtime hashes every shader-cache key and entry; without asm, sha2 0.10 on aarch64 is the portable software rounds, not the
    # ARMv8 SHA-256 instructions every target CPU has (cpufeatures answers sha2 true on Apple platforms).
    'sha2 = { version = "0.10", features = ["asm"] }',
    # The render server's display thread spends most of a frame in the runtime, much of it in small functions across the
    # translator's crates: one optimisation unit with link-time optimisation lets them inline across crate boundaries.
    '[profile.release]', 'panic = "unwind"', 'debug = 1', 'lto = "fat"', 'codegen-units = 1', '',
]))
if args.manifest_only:
    print(manifest)
    raise SystemExit(0)
triple = {'ios': 'aarch64-apple-ios', 'ios27': 'arm64e-apple-ios', 'macos27': 'arm64e-apple-darwin', 'ios17e': 'arm64e-apple-ios',
          'host': 'aarch64-apple-darwin'}[args.target]
ARM64E = args.target in ('ios27', 'macos27', 'ios17e')   # ios17e: iOS 17 arm64e (iPhone15,2 21H16 render server)
# arm64e has no prebuilt std: it is built from rust-src (RUSTC_BOOTSTRAP for -Z); the iPadOS 27 processes that load the plugin are arm64e.
cargo = ['cargo', '+1.98.0'] + (['-Z', 'build-std=std,panic_unwind'] if ARM64E else [])
# The translator source the runtime is built from (its pin and recorded patches), which keys the shader cache: shader priming keeps what it
# finished while this stays the same (PrimeShaders.h).
runtime_id = hashlib.sha256((PIN + '\n' + states[-1]).encode()).hexdigest()[:32]
env = dict(os.environ, NMB_RUNTIME_ID=runtime_id, NMB_FIXTURE_AIR=str(air), NMB_FC_AIR=str(fc_air), NMB_SCANOUT_AIR=str(scanout_air), IPHONEOS_DEPLOYMENT_TARGET='27.0' if args.target == 'ios27' else '17.0', MACOSX_DEPLOYMENT_TARGET='27.0' if args.target == 'macos27' else '14.0')
if ARM64E:
    env['RUSTC_BOOTSTRAP'] = '1'
target_dir = ROOT / ('build/m2v-target-ios17e' if args.target == 'ios17e' else 'build/m2v-target')
log = out / ('build-%s.log' % args.target)
with log.open('w') as stream:
    result = subprocess.run(cargo + ['build', '--release', '--manifest-path', manifest, '--target', triple,
                             '--target-dir', target_dir], env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=1800)
if result.returncode:
    raise SystemExit(log.read_text()[-6000:])
library = target_dir / triple / 'release/libadreno_metal_bridge.a'
final = out / args.target / 'libadreno_metal_bridge.a'
final.parent.mkdir(exist_ok=True)
shutil.copyfile(library, final)
print('PASS: native Metal bridge static library for %s (%d bytes); translator %s' % (args.target, final.stat().st_size, PIN[:12]))
