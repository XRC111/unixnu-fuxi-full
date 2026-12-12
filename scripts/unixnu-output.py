#!/usr/bin/env python3
"""Print absolute paths inside the output tree that `unixnu status --json` reports.

`output` in that JSON is `str(ctx.work)`, and `ctx.work` is `ctx.out_root / name` where
`out_root = expand(args.out or $UNIXNU_OUT or ROOT/'out')` and `expand()` ends in `.resolve()`
(scripts/unixnu/config.py, scripts/unixnu/util.py in the pinned UniXNU checkout). It is therefore
always absolute - never the `out/fuxi` the packaging step in build.yml used to assume by doing
`cd "unixnu/$out"`. That produced `unixnu//Users/.../unixnu/out/fuxi`, and `cd` failed before
mkbootimg ran at all (run 80, "Pack the boot image"). Git Bash on the runner does not fold a doubled
slash away, and even without it `unixnu/` + absolute is still not a path.

Resolving it here instead of in the workflow keeps the two steps that need the tree (pack, check) on
one rule, and reports a missing directory by name rather than as `cd: ... No such file or directory`.

usage: unixnu-output.py [--checkout DIR] [SUBPATH ...]

With no SUBPATH the output directory itself is printed; with one or more, each `output/SUBPATH` is
printed on its own line, and a missing one is an error rather than a path the caller discovers later.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path


def status_output(checkout: Path) -> str:
    """Run `./unixnu status --json` in the checkout and return its `output` field."""
    cli = checkout / 'unixnu'
    if not cli.exists():
        raise SystemExit(f'{cli} is missing; is {checkout} the UniXNU checkout?')
    # cwd matters: the CLI resolves its own ROOT from the script location and remembers the device
    # from out/state.json, which only the checkout's own out/ has.
    result = subprocess.run([str(cli), 'status', '--json'], cwd=str(checkout),
                            capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f'{cli} status --json failed ({result.returncode}):\n' +
                         (result.stderr or result.stdout)[-1500:])
    text = result.stdout
    try:
        return json.loads(text)['output']
    except (ValueError, KeyError):
        # Anything the CLI prints before the object (a warning to stdout, a stray line) would make the
        # strict parse fail; the object is the last thing on stdout, so retry from the first brace.
        start = text.find('{')
        if start >= 0:
            try:
                return json.loads(text[start:])['output']
            except (ValueError, KeyError):
                pass
        raise SystemExit('could not read "output" from `unixnu status --json`:\n' + text[-1500:])


def resolve(checkout: Path, reported: str) -> Path:
    """Absolute output dir, whether the CLI reported it absolute (it does) or relative (it once did)."""
    path = Path(reported)
    if not path.is_absolute():
        path = checkout / path
    return Path(path).resolve()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkout', default='unixnu',
                        help='the UniXNU checkout to ask (default: unixnu, from the workspace root)')
    parser.add_argument('--relative', action='store_true',
                        help='print relative to the checkout instead of absolute')
    parser.add_argument('subpaths', nargs='*', metavar='SUBPATH')
    args = parser.parse_args()

    checkout = Path(args.checkout).resolve()
    out = resolve(checkout, status_output(checkout))
    if not out.is_dir():
        raise SystemExit(f'{out} does not exist; has the build run in this checkout?')

    targets = [out / sub for sub in args.subpaths] or [out]
    missing = [str(target) for target in targets if not target.exists()]
    if missing:
        raise SystemExit('missing under the output tree: ' + ', '.join(missing))

    for target in targets:
        print(target.relative_to(checkout) if args.relative else target)
    return 0


if __name__ == '__main__':
    sys.exit(main())
