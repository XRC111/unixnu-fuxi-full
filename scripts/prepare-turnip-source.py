#!/usr/bin/env python3
"""Put the pinned Mesa source and the tools its build needs where build-turnip-darwin.py expects them.

build-turnip-darwin.py reads .cache/mesa-work, .cache/mesa-venv/bin/meson and .cache/mesa-tools/bin, all of
which a workstation prepares by hand and a clean checkout does not have. It stops at the first one that is
missing with "Build Turnip first", which says what to do but not what that takes.

Everything it needs is pinned in the tree already: scripts/data/adreno-compiler-inputs.json carries the Mesa
commit, the sparse directory list, the patch sequence and the bison release, and the patches themselves are
in patches/mesa/. This fetches the source, applies the patches in the recorded order, and builds the two
tools the build looks for. Nothing here is committed: it all lands under .cache/, which is what the CI cache
keeps between runs.

Idempotent by construction - a cached tree that already has the pinned commit with the patches applied is
left alone - so an actions/cache hit costs a few seconds rather than a re-clone.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

MIB = 1024 ** 2


def log(message):
    print('prepare-turnip-source: ' + message, flush=True)


def run(command, cwd=None, capture=True, env=None):
    result = subprocess.run([str(c) for c in command], cwd=cwd, text=True,
                            capture_output=capture, env=env)
    if result.returncode:
        detail = (result.stderr or result.stdout or '').strip()[-1500:]
        raise SystemExit('prepare-turnip-source: ' + ' '.join(str(c) for c in command) +
                         f' failed ({result.returncode})\n{detail}')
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


# --- Mesa source ---------------------------------------------------------------------------------------

def current_commit(source):
    if not (source / '.git').exists():
        return None
    try:
        return run(['git', '-C', source, 'rev-parse', 'HEAD']).strip()
    except SystemExit:
        return None


def fetch_source(tree, pins):
    source = tree / '.cache/mesa-work'
    mesa = pins['mesa']
    commit = mesa['commit']

    if current_commit(source) == commit:
        log(f'Mesa source already at {commit[:12]}')
        return source

    # A cached tree can hold a different commit (the pin moved). Drop it rather than trying to move a
    # sparse checkout between revisions: the sparse list itself is part of the pin.
    if source.exists() or source.is_symlink():
        log('dropping the cached Mesa checkout for a different pin')
        clear(source)
    source.parent.mkdir(parents=True, exist_ok=True)

    sparse = mesa['sparse_directories']
    # The recorded list is directories only, and the patches rewrite files outside them: meson.build and
    # meson.options at the root, and - because a directory pattern brings its own contents but not its
    # parents - src/meson.build, which is what enters the tree in the first place. VERSION is read by the
    # root meson.build for the project version. The `**/meson.build` glob covers every level at once, 342
    # files and a couple of megabytes, which is cheaper than discovering the next missing one at configure
    # time. Without the root pair `git apply` answers "meson.build: No such file or directory" before any
    # of the real work starts.
    root_files = ['/**/meson.build', '/meson.options', '/meson_options.txt', '/VERSION']
    # Two hosts, tried in order: the primary is what the pin names, the mirror is what usually answers
    # faster from a CI runner. --filter=blob:none keeps the history out of the download and --sparse keeps
    # the working tree to the directories the build reads.
    failures = []
    for url in (mesa['repository'], mesa.get('mirror')):
        if not url:
            continue
        log(f'fetching {commit[:12]} from {url}')
        for command in (
            ['git', 'clone', '--filter=blob:none', '--no-checkout', url, str(source)],
            ['git', '-C', source, 'sparse-checkout', 'init', '--no-cone'],
            ['git', '-C', source, 'sparse-checkout', 'set', '--no-cone'] +
            ['/' + d.strip('/') + '/' for d in sparse] + root_files,
            ['git', '-C', source, 'checkout', '--detach', commit],
        ):
            try:
                run(command)
            except SystemExit as error:
                failures.append(str(error))
                break
        else:
            if current_commit(source) == commit:
                log(f'Mesa source at {commit[:12]}, {len(sparse)} sparse directories')
                return source
        if source.exists() or source.is_symlink():
            clear(source)
    raise SystemExit('prepare-turnip-source: could not fetch the pinned Mesa source\n' + '\n'.join(failures))


def patch_paths(patches):
    """Every file the recorded patches touch, in the b/ spelling the patches carry."""
    paths = set()
    for patch in patches:
        paths.update(re.findall(r'^diff --git a/(\S+) b/\1$', patch.read_text(), re.M))
    return sorted(paths)


def blob_at(source, spec, env=None):
    """sha256 of a blob as git has it: "HEAD:path", or ":path" for the index GIT_INDEX_FILE names."""
    result = subprocess.run(['git', '-C', str(source), 'show', spec], capture_output=True, env=env)
    return hashlib.sha256(result.stdout).hexdigest() if result.returncode == 0 else None


def files_on_disk(source, paths):
    return {path: (hashlib.sha256((source / path).read_bytes()).hexdigest()
                   if (source / path).is_file() else None)
            for path in paths}


def patched_state(source, patches):
    """What each touched file should hold with the patches in, read out of a scratch index.

    An index, not a tree. The sparse checkout marks every un-checked-out file skip-worktree, and
    `read-tree` into a scratch index drops those marks - so `git add -A` there records everything outside
    the sparse list as a deletion, which turns an exactly-right checkout into a mismatch that depends on the
    git version. Comparing the files the patches touch has no such dependency.
    """
    index = source.parent / ('mesa-scratch-index-' + str(os.getpid()))
    env = dict(os.environ, GIT_INDEX_FILE=str(index))
    try:
        run(['git', '-C', source, 'read-tree', 'HEAD'], env=env)
        for patch in patches:
            run(['git', '-C', source, 'apply', '--cached', str(patch)], env=env)
        return {path: blob_at(source, ':' + path, env) for path in patch_paths(patches)}
    finally:
        index.unlink(missing_ok=True)


def pinned_state(source, patches):
    return {path: blob_at(source, 'HEAD:' + path) for path in patch_paths(patches)}


def apply_patches(tree, source, pins):
    patches = [tree / patch for patch in pins['patches']]
    for path in patches:
        if not path.is_file():
            raise SystemExit(f'prepare-turnip-source: {path} is missing; the tree did not carry patches/mesa')

    expected = patched_state(source, patches)
    current = files_on_disk(source, list(expected))
    if current == expected:
        log(f'Mesa patches: all {len(patches)} already applied')
        return
    if current != pinned_state(source, patches):
        # Somewhere between: a killed run, or a patch that half-applied once. Going back to the pinned
        # revision is cheaper to reason about than resuming from an unknown point.
        log('Mesa source is in an intermediate state; resetting to the pinned revision')
        run(['git', '-C', source, 'checkout', '--', '.'])
        run(['git', '-C', source, 'clean', '-qfd'])
    for path in patches:
        run(['git', '-C', source, 'apply', '--whitespace=nowarn', str(path)])

    final = files_on_disk(source, list(expected))
    if final != expected:
        changed = [path for path in expected if final[path] != expected[path]]
        raise SystemExit('prepare-turnip-source: the patched files are not the recorded ones: ' +
                         ', '.join(changed[:10]))
    log(f'Mesa patches: {len(patches)} applied, {len(expected)} files')


# --- Tools ---------------------------------------------------------------------------------------------

def ensure_venv(tree):
    venv = tree / '.cache/mesa-venv'
    meson = venv / 'bin/meson'
    # A cached venv carries an absolute shebang, so a different interpreter between runs leaves a meson
    # that cannot start. Run it rather than trusting the file's presence, and rebuild when it does not.
    if meson.is_file():
        probe = subprocess.run([str(meson), '--version'], capture_output=True, text=True)
        if probe.returncode == 0:
            log('meson venv already present (meson ' + probe.stdout.strip() + ')')
            return
        log('the cached meson venv does not run; rebuilding it')
    if venv.exists() or venv.is_symlink():
        clear(venv)
    # The real path, not the link: venv refuses to build into a symlink ("Unable to create directory"), and
    # the interpreter it writes into the scripts' shebang has to be the one the cache actually holds.
    target = venv.resolve() if venv.is_symlink() else venv
    log('creating the meson venv')
    run([sys.executable, '-m', 'venv', str(target)])
    run([target / 'bin/pip', 'install', '--disable-pip-version-check', '--no-input', '-q',
         'meson>=1.3', 'mako', 'pyyaml', 'packaging'])


def ensure_bison(tree, pins):
    """bison 3.8.2, built from the pinned tarball.

    Mesa's build needs a real bison; macOS ships byacc under the same name and the version in the pin is the
    one the recorded patches and their generated parsers were checked against.
    """
    tools = tree / '.cache/mesa-tools'
    binary = tools / 'bin/bison'
    pin = pins['bison']
    if binary.is_file():
        version = subprocess.run([str(binary), '--version'], capture_output=True, text=True).stdout
        if pin['version'] in version:
            log('bison ' + pin['version'] + ' already present')
            return
    tools.mkdir(parents=True, exist_ok=True)
    archive = tree / '.cache' / f'bison-{pin["version"]}.tar.xz'
    if not archive.is_file() or archive.stat().st_size != pin['bytes']:
        log('downloading bison ' + pin['version'])
        try:
            with urllib.request.urlopen(pin['url'], timeout=180) as response:
                archive.write_bytes(response.read())
        except OSError as error:
            raise SystemExit(f'prepare-turnip-source: could not download {pin["url"]}: {error}')
    raw = archive.read_bytes()
    if len(raw) != pin['bytes'] or hashlib.sha256(raw).hexdigest() != pin['sha256']:
        archive.unlink()
        raise SystemExit('prepare-turnip-source: the bison tarball does not match its pinned digest')

    work = tree / '.cache/bison-build'
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    with tarfile.open(archive) as bundle:
        bundle.extractall(work)
    root = next(work.glob('bison-*'))
    log('building bison ' + pin['version'])
    # --disable-nls: bison's translations need gettext, which a stock macOS does not ship, and nothing here
    # reads its messages.
    run(['./configure', '--prefix', str(tools), '--disable-nls'], cwd=root)
    run(['make', '-j4'], cwd=root)
    run(['make', 'install'], cwd=root)
    shutil.rmtree(work, ignore_errors=True)
    if not binary.is_file():
        raise SystemExit('prepare-turnip-source: bison did not install into ' + str(binary))


def ensure_host_tools():
    """glslangValidator and ninja come from Homebrew; both are checked here so a missing one is named."""
    missing = [tool for tool in ('glslangValidator', 'ninja') if not shutil.which(tool)]
    if missing:
        raise SystemExit('prepare-turnip-source: missing host tools: ' + ', '.join(missing) +
                         ' (brew install glslang ninja)')
    log('host tools present: glslangValidator, ninja')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tree', type=Path, required=True,
                        help='the assembled unixnu tree, which holds scripts/ and patches/mesa')
    parser.add_argument('--source-only', action='store_true',
                        help='fetch and patch Mesa, skip the venv and bison')
    args = parser.parse_args()

    tree = args.tree.resolve()
    pin_path = tree / 'scripts/data/adreno-compiler-inputs.json'
    if not pin_path.is_file():
        raise SystemExit(f'prepare-turnip-source: {pin_path} is missing; --tree is not an assembled tree')
    pins = json.loads(pin_path.read_text())

    source = fetch_source(tree, pins)
    apply_patches(tree, source, pins)
    if args.source_only:
        return 0
    ensure_venv(tree)
    ensure_bison(tree, pins)
    ensure_host_tools()
    log('Turnip inputs ready')
    return 0


if __name__ == '__main__':
    sys.exit(main())
