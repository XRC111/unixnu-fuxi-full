#!/usr/bin/env python3
"""Check the Data-seed tree handling in scripts/seed-data-skip-setup.py without hdiutil.

The payload step that runs this script only exists on a macOS runner, so the decision it makes about the
seed was never covered by anything runnable off the runner. That is how a seed produced by
make-data-seed.py -- a freshly formatted APFS container, which has no directory entries at all -- ended up
hitting the upstream "wrong base image?" guard (CI run 48927474799).

  check-data-seed-skeleton.py

populate() is driven against a plain directory for each shape a runner can present:

  empty     what make-data-seed.py formats; the skeleton has to be created,
  dot-fill  the same volume after macOS dropped .fseventsd/.Trashes on it; still empty,
  device    a device Data volume, which is what the guard was written for; only merge,
  foreign   content but no /mobile; still refused, because that is a different volume.

packed_ramdisk is stubbed: populate() never packs, and the real module lives in the DarwinBoot checkout
that only the build tree has.
"""
import importlib.util, os, plistlib, sys, tempfile, types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.modules.setdefault('packed_ramdisk', types.ModuleType('packed_ramdisk'))
sys.path.insert(0, str(ROOT / 'drivers/DarwinBoot/Test'))

spec = importlib.util.spec_from_file_location('seed_data_skip_setup', ROOT / 'scripts/seed-data-skip-setup.py')
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)

PREFS = ['com.apple.migration', 'com.apple.springboard', 'com.apple.purplebuddy',
         'com.apple.purplebuddy.notbackedup', 'com.apple.managedconfiguration.notbackedup']
failures = []


def check(what, ok, detail=''):
    print(('ok   ' if ok else 'FAIL ') + what + ('' if ok else ': ' + detail))
    if not ok:
        failures.append(what)


def shape(td, kind):
    mount = td / kind
    mount.mkdir()
    if kind == 'dot-fill':
        for name in ('.fseventsd', '.Trashes'):
            (mount / name).mkdir()
    elif kind == 'device':
        prefs = mount / 'mobile/Library/Preferences'
        prefs.mkdir(parents=True)
        (prefs / 'com.apple.springboard.plist').write_bytes(
            plistlib.dumps({'SBExistingKey': 'keep me', 'BKNoWatchdogs': False}, fmt=plistlib.FMT_BINARY))
        for sub in ('containers/Bundle', 'containers/Data/System'):
            (mount / sub).mkdir(parents=True)
    elif kind == 'foreign':
        (mount / 'System/Library').mkdir(parents=True)
    return mount


def plist(mount, name):
    return plistlib.loads((mount / 'mobile/Library/Preferences' / (name + '.plist')).read_bytes())


with tempfile.TemporaryDirectory() as raw:
    td = Path(raw)

    mount = shape(td, 'empty')
    check('empty: populate() reports it filled a fresh volume', seed.populate(mount) is True)
    for rel in seed.SKELETON:
        directory = mount / rel
        check(f'empty: {rel} is a 0755 directory',
              directory.is_dir() and (directory.stat().st_mode & 0o777) == 0o755, str(directory))
    for name in PREFS:
        path = mount / 'mobile/Library/Preferences' / (name + '.plist')
        check(f'empty: {name}.plist is 0600', path.is_file() and (path.stat().st_mode & 0o777) == 0o600, str(path))
    check('empty: Setup is marked done', plist(mount, 'com.apple.purplebuddy').get('SetupDone') is True)
    check('empty: LastSystemVersion is the seeded build',
          plist(mount, 'com.apple.migration').get('LastSystemVersion') == seed.BUILD)
    for sub in ('Bundle', 'Data/System', 'Shared/SystemGroup', 'Temp'):
        check(f'empty: containers/{sub} exists', (mount / 'containers' / sub).is_dir())

    before = {path: path.read_bytes() for path in mount.rglob('*.plist')}
    check('empty: a second run fills nothing', seed.populate(mount) is False)
    check('empty: a second run leaves every plist byte-identical',
          all(path.read_bytes() == data for path, data in before.items()))

    mount = shape(td, 'dot-fill')
    check('dot-fill: treated as a fresh volume', seed.populate(mount) is True)
    check('dot-fill: .fseventsd left alone', (mount / '.fseventsd').is_dir())

    mount = shape(td, 'device')
    check('device: no skeleton written', seed.populate(mount) is False)
    board = plist(mount, 'com.apple.springboard')
    check('device: existing key kept', board.get('SBExistingKey') == 'keep me', str(board))
    check('device: BKNoWatchdogs flipped on', board.get('BKNoWatchdogs') is True, str(board))
    check('device: no mobile/Media invented', not (mount / 'mobile/Media').exists())

    mount = shape(td, 'foreign')
    try:
        seed.populate(mount)
    except SystemExit as error:
        check('foreign: refused by the guard', 'wrong base image' in str(error), str(error))
    else:
        check('foreign: refused by the guard', False, 'populate() returned')
    check('foreign: nothing written into it', not (mount / 'mobile').exists())

print()
print('FAILURES: ' + (', '.join(failures) if failures else 'none'))
sys.exit(1 if failures else 0)
