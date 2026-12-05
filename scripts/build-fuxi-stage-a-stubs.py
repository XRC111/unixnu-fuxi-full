#!/usr/bin/env python3
"""Compile the stage-A stub definitions the kernel link needs.

BootProgress.c, BootLog.c and FuxiTouchProbe.cpp read counters from subsystems this build does not include:
the legacy display transfer, the touch HID probe, the process wait port and the CPU frequency poll. The
references are weak_import, but the kernel is a static Mach-O and ld64 still requires every reference to be
defined, so package/StageAProbeStubs.c and package/StageAStorageStubs.c supply zero-valued definitions.

Both files are C with nothing but stddef.h and stdint.h, so they compile with the recorded bsd_init flags
like the other probes.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# bsd_init.o carries the kernel's own C flags, which is all these files need.
RECIPE_OBJECT = 'bsd/DEVELOPMENT/bsd_init.o.json'

SOURCES = ('StageAProbeStubs.c', 'StageAStorageStubs.c')


def fail(message):
    raise SystemExit('build-fuxi-stage-a-stubs: ' + message)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tree', type=Path,
                        default=Path(os.environ['UNIXNU_TREE']) if os.environ.get('UNIXNU_TREE') else None,
                        help='UniXNU build tree (default: $UNIXNU_TREE)')
    parser.add_argument('sources', nargs='*', help='ignored; board.toml entries stay uniform')
    args = parser.parse_args()
    del args.sources
    tree = args.tree.resolve() if args.tree else ROOT

    recipe = tree / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837' / RECIPE_OBJECT
    if not recipe.is_file():
        fail(f'{recipe} is missing; run "unixnu build kernel" once so XNU records its compile flags')
    record = json.loads(recipe.read_text().strip().rstrip(','))
    arguments = record['arguments']

    out = tree / 'build/fuxi-stage-a-stubs'
    out.mkdir(parents=True, exist_ok=True)

    objects = []
    for name in SOURCES:
        source = tree / 'kits/sheng' / name
        if not source.is_file():
            fail(f'{source} is missing')
        destination = out / (source.stem + '.o')

        command, index = [], 0
        while index < len(arguments):
            value = arguments[index]
            if value == record['file']:
                command.append(str(source))
            elif value == '-o':
                command += ['-o', str(destination)]
                index += 1
            elif value == '-Xclang' and index + 1 < len(arguments) and arguments[index + 1].startswith('-W'):
                index += 1
            elif not value.startswith('-W'):
                command.append(value)
            index += 1

        # No -Werror: these files are plain C but the recorded flags include kernel-header warnings that are
        # not theirs to fix. The object is still checked below.
        result = subprocess.run(command, cwd=record['directory'], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        (out / f'{source.stem}.compile.log').write_text(result.stdout)
        if result.returncode:
            fail(f'{source.name}:\n{result.stdout[-3000:]}')

        blob = destination.read_bytes()
        if blob[:4] != b'\xcf\xfa\xed\xfe':
            fail(f'{destination} is not a 64-bit Mach-O object')
        objects.append(destination)

    archive = out / 'libFuxiStageAStubs.a'
    archive.unlink(missing_ok=True)
    subprocess.run(['xcrun', 'ar', 'rcs', str(archive), *[str(o) for o in objects]], check=True)

    # The link fails on a missing symbol rather than a missing archive, so name them here too.
    defined = subprocess.run(['xcrun', 'nm', '-g', str(archive)], capture_output=True, text=True).stdout
    required = (
        # Counters read by BootProgress.c and BootLog.c.
        'native_legacy_swap_validation_calls', 'native_legacy_swap_validation_reason',
        'native_legacy_swap_validation_result', 'native_legacy_transfer_bytes',
        'native_legacy_transfer_calls', 'native_legacy_transfer_status',
        'native_process_wait_port', 'native_touch_edge_install', 'native_touch_hid_multi',
        'sheng_cpufreq_poll',
        # The HID input probe's state, whose real definition lives in package/HidInputProbe.cpp and whose
        # builders all need a prelink candidate.
        'native_hid_input_probe', 'native_hid_stage', 'native_hid_resource_found',
        'native_hid_class_sizes', 'native_hid_chain', 'native_hid_load_status',
        'native_hid_matching_load_status', 'native_hid_input_meta_status',
        'native_hid_input_registry', 'native_hid_input_props', 'native_hid_input_object',
        # DPU scanout and GPU power statistics read by BootLog.o and NativeAdrenoSubmit.o.
        'native_dpu_pipes', 'native_dpu_stats', 'native_gop_wait_stats',
        'native_gpu_coherence_row', 'native_gpu_dcvs', 'native_gpu_idle_sleeps',
        'native_gpu_idle_spins', 'native_gpu_perf_vote',
        # The GENI SPI master's entry points (drivers/QcomGeniSpi) and the boot-reset hooks. The SPI stubs
        # return GENI_ERR_NODEV, so the touch probe reports no controller until the driver is linked.
        'geni_spi_init', 'geni_spi_setup', 'geni_spi_set_clock', 'geni_spi_read_info',
        'geni_spi_transfer', 'boot_reset_probe', 'boot_reset_bootloader',
        'boot_ui_trace_hot_rows', 'fuxi_buttons_stats', 'native_dpu_more',
    )
    missing = [name for name in required
               if f'_{name}' not in defined]
    if missing:
        fail('the archive does not define: ' + ', '.join(missing))

    print(f'build-fuxi-stage-a-stubs: {archive.relative_to(tree)} '
          f'({archive.stat().st_size} bytes, all {len(required)} counters defined)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
