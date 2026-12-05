#!/usr/bin/env python3
"""Prepare the three solver payloads; system installation is a separate step."""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

PACKAGE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('solver_install', PACKAGE / 'install.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


def fetch(record, cache, offline):
    target = cache / record['filename']
    if not target.exists():
        deploy.require(not offline, 'Missing cached archive: ' + target.name)
        with tempfile.NamedTemporaryFile(dir=cache, prefix='.download-') as temporary:
            subprocess.run(['curl', '--fail', '--location', '--retry', '2', '--proto', '=https',
                            '--proto-redir', '=https', '--output', temporary.name, record['url']], check=True)
            deploy.require(deploy.checksum(Path(temporary.name)) == record['sha256'], 'Download checksum mismatch')
            os.chmod(temporary.name, 0o644)
            os.link(temporary.name, target)
    deploy.require(target.is_file() and not target.is_symlink() and
                   deploy.checksum(target) == record['sha256'], 'Archive changed: ' + target.name)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=PACKAGE / 'packages')
    parser.add_argument('--output', type=Path, default=PACKAGE / 'prepared')
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--download-only', action='store_true')
    parser.add_argument('--jobs', type=int, default=8)
    args = parser.parse_args()
    deploy.require(sys.version_info >= (3, 12), 'Preparation requires Python >= 3.12 for tar data filtering')
    cache, output = args.cache.absolute(), args.output.absolute()
    for path in (cache.resolve(), output.parent.resolve()):
        deploy.require(not any(path == root or root in path.parents for root in (Path('/tmp'), Path('/var/tmp'))),
                       'Use an explicit working directory outside host temporary storage')
    sources = json.loads((PACKAGE / 'sources.json').read_text())['packages']
    if args.offline:
        deploy.require(cache.is_dir(), 'Offline cache is missing')
    cache.mkdir(parents=True, exist_ok=True)
    archives = {name: fetch(record, cache, args.offline) for name, record in sources.items()}
    if args.download_only:
        return
    deploy.require(args.jobs > 0 and not output.exists() and not output.is_symlink(), 'Invalid jobs or existing output')
    deploy.require(output.parent.is_dir(), 'Create the output parent first')
    deploy.require(shutil.which('bwrap') is not None, 'MUMPS preparation requires bubblewrap and user namespaces')
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.solver-build-') as temporary:
        work = Path(temporary)
        payload = work / 'prepared'
        payload.mkdir()
        with tarfile.open(archives['cudss']) as archive:
            archive.extractall(work / 'archive', filter='data')
        shutil.move(work / 'archive' / sources['cudss']['filename'].removesuffix('.tar.xz'), payload / 'cudss')
        wheelhouse = work / 'wheels'
        wheelhouse.mkdir()
        shutil.copyfile(archives['pypardiso'], wheelhouse / archives['pypardiso'].name)
        (work / 'tmp').mkdir()
        env = dict(os.environ, TMPDIR=str(work / 'tmp'), TMP=str(work / 'tmp'), TEMP=str(work / 'tmp'),
                   PYTHONDONTWRITEBYTECODE='1', PIP_NO_CACHE_DIR='1', PIP_DISABLE_PIP_VERSION_CHECK='1')
        subprocess.run([sys.executable, '-B', '-m', 'pip', 'install', '--no-index', '--no-deps', '--no-compile',
                        '--find-links', str(wheelhouse), '--target', str(payload / 'pypardiso'),
                        'pypardiso==' + sources['pypardiso']['version']], env=env, check=True)
        build = work / 'mumps-build'
        (build / 'tmp').mkdir(parents=True)
        (build / 'home').mkdir()
        command = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
                   '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--tmpfs', '/var/tmp']
        for path in ('/usr', '/etc', '/opt/devtools', '/opt/modules', '/bin', '/sbin', '/lib', '/lib64'):
            if Path(path).is_symlink():
                command += ['--symlink', os.readlink(path), path]
            elif Path(path).exists():
                command += ['--ro-bind', path, path]
        command += ['--ro-bind', str(archives['mumps']), '/source.tar.gz',
                    '--ro-bind', str(PACKAGE / 'compile-mumps.sh'), '/compile-mumps.sh',
                    '--bind', str(build), '/build', '--chdir', '/build',
                    '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/build/home',
                    '--setenv', 'TMPDIR', '/build/tmp', '--setenv', 'LC_ALL', 'C',
                    '/bin/bash', '/compile-mumps.sh', str(deploy.PREFIXES['mumps']), str(deploy.MKL_PREFIX),
                    'intel/mkl/2024.2', deploy.MPI_MODULE, str(args.jobs), sources['mumps']['sha256'],
                    *deploy.DEPENDENCIES[:2]]
        subprocess.run(command, check=True)
        shutil.move(build / 'payload', payload / 'mumps')
        for path in payload.rglob('*'):
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
        release = dict(schema=1, sources=sources, prefixes={key: str(value) for key, value in deploy.PREFIXES.items()},
                       files={key: deploy.inventory(payload / key) for key in deploy.PREFIXES})
        (payload / 'release.json').write_text(json.dumps(release, indent=2, sort_keys=True) + '\n')
        (payload / 'release.json').chmod(0o644)
        with deploy.locked(output.parent):
            deploy.require(not output.exists() and not output.is_symlink(), 'Output appeared during preparation')
            payload.rename(output)
    print('Prepared:', output)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as error:
        raise SystemExit('Preparation stopped: ' + str(error)) from error
