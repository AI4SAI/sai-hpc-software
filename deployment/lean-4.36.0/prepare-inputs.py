#!/usr/bin/env python3
"""Fetch pinned upstream inputs on a connected workstation for offline SAI assembly."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import subprocess

VERSION = '4.36.0'
LEAN_SHA = '2b7ab1ed8b92d2e6abfaf41344823b510064dbc9c0260cac73eb496ab2dea6eb'
MATHLIB_SHA = 'fc4f59e577feb1a4956671bc04ac18aaaf8cd842'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def call(args, **kwargs):
    return subprocess.run(list(map(str, args)), check=True, **kwargs)


def fetch(path, url, sha):
    if not path.exists():
        path.mkdir(parents=True)
        call(['git', 'init', '-q'], cwd=path)
        call(['git', 'remote', 'add', 'origin', url], cwd=path)
        call(['git', 'fetch', '-q', '--depth', '1', 'origin', sha], cwd=path)
        call(['git', 'checkout', '-q', '--detach', 'FETCH_HEAD'], cwd=path)
    actual = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=path, text=True).strip()
    if actual != sha:
        raise ValueError('wrong source revision: ' + str(path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('work', type=Path)
    args = parser.parse_args()
    work = args.work.resolve()
    inputs = work / 'inputs'
    inputs.mkdir(parents=True, exist_ok=True)
    archive = inputs / 'lean-4.36.0-linux.tar.zst'
    url = 'https://github.com/leanprover/lean4/releases/download/v4.36.0/' + archive.name
    if not archive.exists():
        call(['curl', '-fL', '--retry', '2', '--connect-timeout', '20', '-o', archive, url])
    if digest(archive) != LEAN_SHA:
        raise ValueError('Lean archive differs from upstream release digest')
    toolchain = work / 'staging/lean-4.36.0-linux'
    if not toolchain.exists():
        toolchain.parent.mkdir(parents=True, exist_ok=True)
        call(['tar', '--zstd', '-xf', archive, '-C', toolchain.parent])
    mathlib = work / 'staging/mathlib'
    fetch(mathlib, 'https://github.com/leanprover-community/mathlib4.git', MATHLIB_SHA)
    manifest = json.loads((mathlib / 'lake-manifest.json').read_text())
    def dependency(package):
        fetch(mathlib / '.lake/packages' / package['name'], package['url'], package['rev'])
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(dependency, manifest['packages']))
    environment = dict(os.environ, PATH=str(toolchain / 'bin') + ':' + os.environ['PATH'],
                       LEAN_NUM_THREADS='4', MATHLIB_CACHE_DIR=str(work / 'cache'))
    for key in ('LEAN_PATH', 'LEAN_SRC_PATH', 'ELAN_TOOLCHAIN'):
        environment.pop(key, None)
    with (work / 'cache-get.log').open('w') as log:
        call([toolchain / 'bin/lake', 'exe', 'cache', 'get'], cwd=mathlib, env=environment,
             stdout=log, stderr=subprocess.STDOUT)
    if json.loads((mathlib / 'lake-manifest.json').read_text()) != manifest:
        raise ValueError('upstream dependency lock changed')
    output = inputs / 'mathlib-4.36.0-offline.tar.zst'
    if output.exists():
        raise ValueError('input archive already exists; use a new preparation directory')
    call(['tar', '-I', 'zstd -T4 -3', '-cf', output, '-C', mathlib, '.'])
    provenance = dict(lean_version=VERSION, lean_url=url, lean_sha256=LEAN_SHA,
        mathlib_repository='https://github.com/leanprover-community/mathlib4.git',
        mathlib_commit=MATHLIB_SHA, mathlib_manifest=manifest,
        mathlib_archive_sha256=digest(output), cache_get_log_sha256=digest(work / 'cache-get.log'),
        toolchain_policy='official portable x86_64 binaries, qualified on DSPRHBM; not a native ISA rebuild')
    (inputs / 'provenance.json').write_text(json.dumps(provenance, indent=2) + '\n')
    (inputs / 'SHA256SUMS').write_text(''.join(digest(p) + '  ' + p.name + '\n'
        for p in [archive, output, inputs / 'provenance.json']))
    print('Pinned offline inputs ready: ' + str(inputs))


if __name__ == '__main__':
    main()
