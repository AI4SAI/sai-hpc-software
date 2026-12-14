#!/usr/bin/env python3
"""Export accepted SIFs at their compiled prefixes; install the selector last."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

PACKAGE = Path(__file__).resolve().parent
sys.path.insert(0, str(PACKAGE / 'tools' if (PACKAGE / 'tools').is_dir() else PACKAGE.parents[1] / 'controller'))
from export_native import export_image, verify_export
from native_module import render_native_selector
from release_contract import validate_identity
from source_cache import checksum

PARTITIONS = {'4V100', '16V100', '8V100V0'}
MODULE = Path('/opt/modules/modulefiles/apps/openmm/8.6.1-auto')


def plain(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('expected canonical absolute path: ' + str(path))
    for parent in [*reversed(path.parents), path]:
        if parent.is_symlink():
            raise ValueError('symlink in installation path: ' + str(parent))
    return path


def local_file(name):
    path = Path(name)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError('package file escapes its directory')
    return plain(PACKAGE / path)


def load_release():
    manifest = local_file('release.json')
    if not manifest.is_file():
        raise ValueError('run the installer from a prepared administrator package, not the source checkout')
    release = json.loads(manifest.read_text())
    rows = release['deliveries']
    if (release['schema'] != 1 or release['software'] != 'openmm' or release['version'] != '8.6.1'
            or len(rows) != 3 or {r['identity']['partition'] for r in rows} != PARTITIONS
            or len({r['image_sha256'] for r in rows}) != 3):
        raise ValueError('expected exactly the three V100 partitions')
    for row in rows:
        identity = validate_identity(row['identity'])
        if identity['software'] != 'openmm' or identity['source_sha'] != 'b399af4725573963b46d6c1083fdcf7a37615857':
            raise ValueError('wrong source identity')
        partition = identity['partition']
        if (identity['track'] != 'release' or identity['source_version'] != '8.6.1'
                or identity['source_ref'] != '8.6.1' or identity['schema'] != 2):
            raise ValueError('wrong release')
        if (row['image'] != 'images/openmm-8.6.1-' + partition + '.sif'
                or row['acceptance'] != 'evidence/' + partition + '/completed.json'
                or row['export_receipt']['image_sha256'] != row['image_sha256']
                or row['export_receipt']['expected_install_prefixes'] != [identity['install_prefix']]):
            raise ValueError('wrong image, evidence or export for ' + partition)
        if (row['accounting']['Partition'] != partition or row['accounting']['State'] != 'COMPLETED'
                or row['accounting']['ExitCode'] != '0:0'):
            raise ValueError('unaccepted Slurm job')
        proof = local_file(row['acceptance'])
        if checksum(proof) != row['acceptance_sha256']:
            raise ValueError('acceptance evidence changed')
        accepted = json.loads(proof.read_text())
        if (accepted.get('accepted') is not True or accepted['identity'] != identity
                or accepted['image_sha256'] != row['image_sha256']
                or accepted['routes'] != ['sif', 'extracted-layout', 'extracted-native']
                or accepted['job'] != row['accounting']['JobID']):
            raise ValueError('acceptance does not match this image, source and job')
    selectors = {render_native_selector(row['identity']) for row in rows}
    if len(selectors) != 1 or local_file(MODULE.name).read_text() != selectors.pop():
        raise ValueError('partition selector differs from the verified generator')
    return release


def check_sources(release):
    for row in release['deliveries']:
        image = local_file(row['image'])
        if not image.is_file() or image.stat().st_mode & 0o222 or checksum(image) != row['image_sha256']:
            raise ValueError('missing, writable or changed SIF: ' + str(image))
    for path in ('/opt/devtools/anaconda3/bin/python', '/opt/devtools/nvidia/cuda-12.4.1/lib64/libnvrtc.so.12',
                 '/opt/devtools/nvidia/cuda-12.4.1/lib64/libcufft.so.11',
                 '/usr/lib/x86_64-linux-gnu/libstdc++.so.6',
                 '/opt/modules/modulefiles/devtools/cuda/12.4.1'):
        if not Path(path).exists():
            raise ValueError('required site dependency is absent: ' + path)
    symbols = subprocess.check_output(['/usr/bin/readelf', '--version-info',
                                       '/usr/lib/x86_64-linux-gnu/libstdc++.so.6'], text=True)
    if 'GLIBCXX_3.4.32' not in symbols:
        raise ValueError('system C++ runtime does not support the compiled GCC 13 ABI')


def verify_tree(row, destination):
    return verify_export(destination, row['export_receipt'], row['image_sha256'], [row['identity']])


def operate(release, root, install=False):
    root = plain(root)
    # Check every existing tree before writing any new installation.
    for row in release['deliveries']:
        destination = plain(root / row['identity']['install_prefix'].lstrip('/'))
        if destination.exists():
            verify_tree(row, destination)
        elif not install:
            raise ValueError('not installed: ' + str(destination))
    module = plain(root / MODULE.relative_to('/'))
    content = local_file(MODULE.name).read_bytes()
    if module.exists() and module.read_bytes() != content:
        raise ValueError('existing different module preserved: ' + str(module))
    if install:
        for row in release['deliveries']:
            destination = root / row['identity']['install_prefix'].lstrip('/')
            if not destination.exists():
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                receipt = export_image(local_file(row['image']), row['image_sha256'], destination,
                                       prefixes=[row['identity']['install_prefix']])
                if receipt != row['export_receipt']:
                    raise ValueError('export differs from accepted inventory; preserved at ' + str(destination))
            verify_tree(row, destination)
        module.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        if not module.exists():
            with module.open('xb') as output:
                output.write(content)
            module.chmod(0o644)
    if not module.is_file() or module.read_bytes() != content:
        raise ValueError('module not installed')
    print(json.dumps(dict(verified=True, root=str(root), module=str(module),
                          partitions=sorted(PARTITIONS), physical_install=root == Path('/'))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--check', action='store_true', help='check source images and evidence only (default)')
    group.add_argument('--install', action='store_true', help='extract files, verify them and publish the module')
    group.add_argument('--verify', action='store_true', help='verify installed files without reading images')
    parser.add_argument('--root', type=Path, default=Path('/'), help='private staging root; / is administrator-only')
    args = parser.parse_args()
    os.umask(0o022)
    release = load_release()
    if not args.verify:
        check_sources(release)
    if args.install or args.verify:
        operate(release, args.root, install=args.install)
    else:
        print('Accepted images and evidence verified; no installation performed.')


if __name__ == '__main__':
    main()
