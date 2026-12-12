#!/usr/bin/env python3
"""Check scripts/unixnu-output.py against fake checkouts, without a real UniXNU build.

The bug it covers is a path shape, and a path shape is all a test needs: `unixnu status --json` reports
`output` as an absolute path (run 80 failed because build.yml prefixed it with `unixnu/`), so the
interesting cases are "already absolute", "relative, as the old comment believed", and the failure the
workflow used to hit as `cd: no such file or directory` on a path nobody printed.

  check-unixnu-output.py

Each fake checkout holds an executable `unixnu` that prints a canned status object, so the helper is
driven end to end - argument parsing, subprocess, JSON, path resolution - not just its resolver.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'scripts/unixnu-output.py'
failures = []


def check(name, condition, detail=''):
    print(('ok   ' if condition else 'FAIL ') + name + (('  ' + detail) if detail and not condition else ''))
    if not condition:
        failures.append(name)


FAKE_CLI = """#!/usr/bin/env python3
import json, sys
if '--json' not in sys.argv:
    sys.exit('expected --json')
print(json.dumps({'device': 'fake', 'output': '__OUTPUT__'}))
"""


def checkout(root: Path, reported=None) -> Path:
    """A directory that looks like the UniXNU checkout: an `unixnu` CLI and an output tree.

    `reported` is what the fake CLI prints as `output`; None means the absolute path, which is what the
    real one does.
    """
    out = root / 'out' / 'fuxi'
    (out / 'payload').mkdir(parents=True, exist_ok=True)
    (out / 'payload' / 'payload.img').write_bytes(b'x')
    (out / 'boot').mkdir(parents=True, exist_ok=True)
    (out / 'boot' / 'bootimage.json').write_text('{}')
    cli = root / 'unixnu'
    cli.write_text(FAKE_CLI.replace('__OUTPUT__', str(out) if reported is None else reported))
    cli.chmod(0o755)
    return root


def run(*args):
    result = subprocess.run([sys.executable, str(HELPER), *map(str, args)],
                            capture_output=True, text=True)
    return result.returncode, result.stdout.strip(), (result.stderr or '').strip()


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)

    # 1. What the pinned CLI does: an absolute path already. It has to come back unchanged.
    absolute = checkout(tmp / 'abs')
    (absolute / 'out' / 'fuxi' / 'payload').mkdir(parents=True, exist_ok=True)
    (absolute / 'out' / 'fuxi' / 'payload' / 'payload.img').write_bytes(b'x')
    code, out, err = run('--checkout', absolute)
    check('absolute output is printed as-is', code == 0 and out == str((absolute / 'out' / 'fuxi').resolve()),
          f'{code} {out!r} {err!r}')

    code, out, err = run('--checkout', absolute, 'payload/payload.img')
    check('subpath resolves under an absolute output',
          code == 0 and out == str((absolute / 'out' / 'fuxi' / 'payload' / 'payload.img').resolve()),
          f'{code} {out!r} {err!r}')

    # 2. The shape the workflow's old comment described. Still has to resolve, so a CLI that goes back to
    #    printing `out/fuxi` does not re-break the step in the other direction.
    relative = checkout(tmp / 'rel', reported='out/fuxi')
    code, out, err = run('--checkout', relative)
    check('relative output resolves against the checkout',
          code == 0 and out == str((relative / 'out' / 'fuxi').resolve()), f'{code} {out!r} {err!r}')

    # 3. A missing subpath is an error naming the path, not a path handed to mkbootimg.
    code, out, err = run('--checkout', absolute, 'payload/payload.img', 'boot/bootimage.json',
                         'gpu/missing.bin')
    check('missing subpath fails and names it', code != 0 and 'gpu/missing.bin' in err,
          f'{code} {out!r} {err!r}')
    check('missing subpath fails quietly on stdout', out == '', repr(out))

    # 4. An output directory that does not exist yet is reported, not resolved to something plausible.
    empty = checkout(tmp / 'empty')
    shutil.rmtree(empty / 'out')
    code, out, err = run('--checkout', empty)
    check('absent output directory is an error', code != 0 and 'does not exist' in err,
          f'{code} {out!r} {err!r}')

    # 5. A CLI that fails is reported with its stderr, not as a JSON decode traceback.
    broken = tmp / 'broken'
    broken.mkdir()
    (broken / 'unixnu').write_text('#!/bin/sh\necho "no device repository" >&2\nexit 2\n')
    (broken / 'unixnu').chmod(0o755)
    code, out, err = run('--checkout', broken)
    check('failed status reports the CLI stderr', code != 0 and 'no device repository' in err,
          f'{code} {out!r} {err!r}')

    # 6. A warning printed to stdout before the object still parses: the CLI has done that before.
    noisy = tmp / 'noisy'
    noisy.mkdir()
    body = str((noisy / 'out' / 'fuxi'))
    (noisy / 'out' / 'fuxi').mkdir(parents=True)
    (noisy / 'unixnu').write_text(
        '#!/usr/bin/env python3\nimport json\n'
        'print("== feeds: using lock")\n'
        'print(json.dumps({"output": ' + json.dumps(body) + '}))\n')
    (noisy / 'unixnu').chmod(0o755)
    code, out, err = run('--checkout', noisy)
    check('leading noise on stdout is tolerated', code == 0 and out == body, f'{code} {out!r} {err!r}')

print()
if failures:
    print(f'{len(failures)} check(s) failed: ' + ', '.join(failures))
    sys.exit(1)
print('all checks passed')
