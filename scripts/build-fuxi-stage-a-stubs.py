#!/usr/bin/env python3
"""Compile the stage-A stub definitions the kernel link needs.

BootProgress.c, BootLog.c and FuxiTouchProbe.cpp read counters from subsystems this build does not include:
the legacy display transfer, the touch HID probe, the process wait port and the CPU frequency poll. The
references are weak_import, but the kernel is a static Mach-O and ld64 still requires every reference to be
defined, so package/StageAProbeStubs.c and package/StageAStorageStubs.c supply zero-valued definitions.

Both files are C with nothing but stddef.h and stdint.h, so they compile with the recorded bsd_init flags
like the other probes.

A stub definition is only correct while the subsystem that owns the symbol is absent. Once its archive is
on the link line the archive owns the symbol, and a stub definition of the same name becomes a duplicate:
ld64 pulls a stub member in to resolve one symbol and the whole member arrives, so every other definition
in it collides with the real one. Both files say this in their own header - "when a subsystem is really
built, its archive takes the symbol over and this file must drop it" - but nothing enforced it, and the
first build that reached the real link stopped on 46 duplicate symbols.

This script therefore reads the symbol table of every archive already built in the tree and drops the stub
definitions those archives already provide, compiling what is left. archive-24 runs after every other
archive builder, so the inputs are complete. A symbol that no archive provides keeps its stub, which is
what the link needs; a symbol an archive provides is left to that archive, which is what the subsystem
really reports.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# bsd_init.o carries the kernel's own C flags, which is all these files need.
RECIPE_OBJECT = 'bsd/DEVELOPMENT/bsd_init.o.json'

SOURCES = ('StageAProbeStubs.c', 'StageAStorageStubs.c')

# The definition forms these two files use. Data definitions are one line; a function header may put the
# return type and the name on separate lines, in either the ANSI or the K&R layout the file mixes, so the
# header is read across lines rather than per line.
#
# A qualifier can also follow the pointer, as in "const char *volatile native_ufs_root_failure", so the
# declarator part accepts stars and qualifiers in any order rather than only trailing stars. A "struct X;"
# forward declaration has no declarator and therefore does not match: it declares no symbol and stays.
QUALIFIER = r'(?:volatile|const|static|unsigned|signed|extern)'
BASE = r'(?:uint\d+_t|int\d+_t|unsigned|int|char|uint64_t|int32_t|size_t|void)'
# After the base type, any run of stars and qualifiers: "*volatile", "* const", "**", "volatile *".
DECLARATOR = r'(?:\s*(?:[*]|' + QUALIFIER + r'\b))*'
TYPE = r'(?:' + QUALIFIER + r'\s+)*' + BASE + r'\b' + DECLARATOR + r'\s*'
DATA = re.compile(r'^' + TYPE + r'([A-Za-z_]\w*)\s*(\[[^\]]*\])*\s*(?:=|;)')
# A function header, possibly with the return type on its own line: "void\nname (" or "void name (".
FUNCTION = re.compile(r'^' + TYPE + r'(?:\n\s*)?([A-Za-z_]\w*)\s*\(')


def fail(message):
    raise SystemExit('build-fuxi-stage-a-stubs: ' + message)


def archive_symbols(tree: Path) -> set:
    """Every symbol the archives already built in this tree define.

    Both roots are scanned: the archive builders write under build/, and the USB debug archive the defconfig
    links comes from a cache directory of its own (.cache/fuxi-qud-build). A definition living outside build/
    is still on the link line, so leaving it out would keep a stub that collides with it.

    Only the stage-A stub archive itself is skipped: it is what this script is writing, and its previous
    build products are the definitions being replaced.
    """
    defined = set()
    archives = [p for p in (tree / 'build').rglob('*.a')]
    if (tree / '.cache').is_dir():
        archives += list((tree / '.cache').rglob('*.a'))
    # The kernel's own objects are on the link line too and are not in any archive: bsd_init.o defines
    # native_owner_root_accepted, which StageAStorageStubs.c also defines. A stub that collides with the
    # kernel itself has to be dropped exactly like one that collides with an archive.
    objroot = tree / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837'
    objects = sorted(objroot.rglob('*.o')) if objroot.is_dir() else []
    for archive in sorted(archives):
        if archive.name == 'libFuxiStageAStubs.a':
            continue
        listing = subprocess.run(['xcrun', 'nm', '-g', '--defined-only', str(archive)],
                                 capture_output=True, text=True).stdout
        for line in listing.splitlines():
            parts = line.split()
            # Mach-O nm prints "<address> <type> <name>", and a C symbol carries one leading underscore.
            # Strip exactly one: the stubs are all C, and stripping every underscore would fold a C++
            # mangled name onto a different symbol.
            if len(parts) >= 3:
                name = parts[-1]
                defined.add(name[1:] if name.startswith('_') else name)
    # One nm per object would be thousands of process launches for a full XNU objroot; nm takes them all
    # in one invocation and prefixes each group with the file it came from.
    for start in range(0, len(objects), 200):
        batch = objects[start:start + 200]
        listing = subprocess.run(['xcrun', 'nm', '-g', '--defined-only', *[str(o) for o in batch]],
                                 capture_output=True, text=True).stdout
        for line in listing.splitlines():
            parts = line.split()
            if len(parts) >= 3:
                name = parts[-1]
                defined.add(name[1:] if name.startswith('_') else name)
    return defined


def prune(text: str, taken: set) -> tuple:
    """Drop the definitions whose symbol an archive already provides.

    Returns the pruned source and the names that were dropped. Everything that is not a definition - the
    includes, the comments that explain why a stub exists - is kept, so a dropped definition takes its own
    body with it and leaves the reasoning around it intact.

    The scan runs over character offsets rather than lines because a function header may put the return
    type and the name on separate lines, and a definition has to be recognised from its start to the brace
    that closes its body.
    """
    kept, dropped = [], []
    position = 0
    while position < len(text):
        rest = text[position:]

        data = DATA.match(rest)
        if data:
            name = data.group(1)
            end = position + data.end()
            # DATA ends just before the ';' or the '=' of an initialiser. Only the initialiser form has to
            # look further, and only as far as the semicolon that closes this one definition - searching
            # from an earlier offset would swallow whatever follows, including the next function.
            if text[end - 1] != ';':
                semi = text.find(';', end)
                end = semi + 1 if semi != -1 else end
            if name in taken:
                dropped.append(name)
            else:
                kept.append(text[position:end])
            position = end
            continue

        function = FUNCTION.match(rest)
        # A prototype ends in ';' and defines nothing; only a body defines the symbol.
        if function:
            name = function.group(1)
            header_end = position + function.end()
            brace = text.find('{', header_end)
            semi = text.find(';', header_end)
            if brace != -1 and (semi == -1 or brace < semi):
                depth, cursor = 0, brace
                while cursor < len(text):
                    if text[cursor] == '{':
                        depth += 1
                    elif text[cursor] == '}':
                        depth -= 1
                        if depth == 0:
                            cursor += 1
                            break
                    cursor += 1
                if name in taken:
                    dropped.append(name)
                else:
                    kept.append(text[position:cursor])
                position = cursor
                continue

        newline = text.find('\n', position)
        end = newline + 1 if newline != -1 else len(text)
        kept.append(text[position:end])
        position = end
    return ''.join(kept), dropped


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

    taken = archive_symbols(tree)
    print(f'build-fuxi-stage-a-stubs: {len(taken)} symbols already defined by the built archives')

    objects = []
    for name in SOURCES:
        source = tree / 'kits/sheng' / name
        if not source.is_file():
            fail(f'{source} is missing')
        # Compile the pruned source, not the file in the tree: the tree copy stays the record of what this
        # board may have to stub, and the object carries only the definitions still missing from the link.
        pruned, dropped = prune(source.read_text(), taken)
        generated = out / f'{source.stem}.pruned.c'
        generated.write_text(pruned)
        if dropped:
            print(f'build-fuxi-stage-a-stubs: {source.name} dropped {len(dropped)} definition(s) '
                  f'an archive already provides: {", ".join(sorted(dropped))}')
        destination = out / (source.stem + '.o')

        command, index = [], 0
        while index < len(arguments):
            value = arguments[index]
            if value == record['file']:
                command.append(str(generated))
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
    # A definition this archive still carries for a symbol an archive or the kernel already defines is a
    # duplicate the link will stop on. Report it here, where the name and the owner are both known, rather
    # than leaving ld64 to truncate the list: it prints a handful of pairs and then only a count.
    leaked = subprocess.run(['xcrun', 'nm', '-g', '--defined-only', str(archive)],
                            capture_output=True, text=True).stdout
    collisions = sorted({parts[-1][1:] if parts[-1].startswith('_') else parts[-1]
                         for parts in (line.split() for line in leaked.splitlines())
                         if len(parts) >= 3} & taken)
    if collisions:
        fail('this archive still defines symbols another link input already defines: '
             + ', '.join(collisions))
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
               if f'_{name}' not in defined and name not in taken]
    if missing:
        fail('neither this archive nor any built archive defines: ' + ', '.join(missing))

    answered = sum(1 for name in required if f'_{name}' in defined)
    print(f'build-fuxi-stage-a-stubs: {archive.relative_to(tree)} '
          f'({archive.stat().st_size} bytes, {answered} of {len(required)} counters stubbed here, '
          f'the rest answered by the archives that own them)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
