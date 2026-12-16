#!/usr/bin/env python3
"""Administrator extraction of a qualified Lean SIF. Default: check only."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from inventory import inventory, check_permissions

PACKAGE = Path(__file__).resolve().parent
PREFIX = Path('/opt/apps/lean/4.36.0/DSPRHBM')
MODULE = Path('/opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm')
APPTAINER = '/opt/devtools/apptainer/1.4.4/bin/apptainer'


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def plain(path):
    require(path.is_absolute() and '..' not in path.parts, 'noncanonical path')
    for parent in [*reversed(path.parents), path]:
        require(not parent.is_symlink(), 'symlink in installation path: ' + str(parent))


def load():
    release = json.loads((PACKAGE / 'release.json').read_text())
    require(release['prefix'] == str(PREFIX) and release['version'] == '4.36.0' and
            release['partition'] == 'DSPRHBM' and release['accepted'] is True, 'wrong release')
    for name in ('payload.json', MODULE.name, 'completed.json'):
        require(digest(PACKAGE / name) == release['files'][name], 'metadata changed: ' + name)
    accepted = json.loads((PACKAGE / 'completed.json').read_text())
    require(accepted['accepted'] is True and accepted['prefix'] == str(PREFIX) and
            accepted['image_sha256'] == release['image_sha256'], 'wrong acceptance record')
    rows = json.loads((PACKAGE / 'payload.json').read_text())
    paths = [row['path'] for row in rows]
    require(len(paths) == len(set(paths)) and all(not Path(p).is_absolute() and '..' not in Path(p).parts
            for p in paths), 'unsafe inventory')
    require('bin/lean' in paths and 'bin/lake' in paths and 'share/mathlib/Mathlib.lean' in paths,
            'incomplete toolchain')
    return release, rows


def check(release, rows, root, *, installed=False):
    plain(root)
    target = root / PREFIX.relative_to('/')
    module = root / MODULE.relative_to('/')
    plain(target); plain(module)
    if not installed:
        image = PACKAGE / 'lean-4.36.0-mathlib-DSPRHBM.sif'
        plain(image)
        require(digest(image) == release['image_sha256'], 'SIF checksum changed')
    if installed or target.exists():
        require(target.is_dir() and inventory(target) == rows, 'installed files differ')
        check_permissions(target)
    if installed or module.exists():
        require(module.is_file() and module.read_bytes() == (PACKAGE / MODULE.name).read_bytes(),
                'existing module differs; refusing replacement')


def install(release, rows, root):
    check(release, rows, root)
    target = root / PREFIX.relative_to('/')
    module = root / MODULE.relative_to('/')
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        check(release, rows, root)
        if not target.exists():
            image = PACKAGE / 'lean-4.36.0-mathlib-DSPRHBM.sif'
            listing = subprocess.check_output([APPTAINER, 'sif', 'list', str(image)], text=True)
            offsets = [int(line.split('|')[3].strip().split('-')[0]) for line in listing.splitlines()
                       if 'FS (Squashfs/*System/amd64)' in line]
            require(len(offsets) == 1, 'ambiguous SIF filesystem')
            stage = target.with_name('.DSPRHBM.incoming-' + str(os.getpid()))
            require(not stage.exists() and not stage.is_symlink(), 'staging directory exists')
            subprocess.run(['unsquashfs', '-no-progress', '-processors', '4', '-no-xattrs',
                '-offset', str(offsets[0]), '-d', str(stage), str(image), str(PREFIX).lstrip('/')], check=True)
            payload = stage / PREFIX.relative_to('/')
            require(inventory(payload) == rows, 'extracted files differ')
            check_permissions(payload)
            require(not target.exists() and not target.is_symlink(), 'destination appeared')
            payload.rename(target)
            shutil.rmtree(stage)
        module.parent.mkdir(parents=True, exist_ok=True)
        plain(module)
        if not module.exists():
            with module.open('xb') as stream:
                stream.write((PACKAGE / MODULE.name).read_bytes())
            module.chmod(0o644)
        check(release, rows, root, installed=True)
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--check', action='store_true')
    group.add_argument('--install', action='store_true')
    group.add_argument('--verify', action='store_true')
    parser.add_argument('--private-root', type=Path, help='private rehearsal root; default is the public prefix')
    args = parser.parse_args()
    root = args.private_root.absolute() if args.private_root else Path('/')
    release, rows = load()
    if args.install:
        install(release, rows, root)
    else:
        check(release, rows, root, installed=args.verify)
    print('LEAN_' + ('INSTALLED' if args.install else 'VERIFIED' if args.verify else 'PREFLIGHT_PASSED'))


if __name__ == '__main__':
    main()
