#!/usr/bin/env python3
"""Build an amd64 candidate payload for qualification, using rootless bubblewrap."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile

import install
import prepare


IMAGE = 'noble-server-cloudimg-amd64-root.tar.gz'
IMAGE_URL = 'https://cloud-images.ubuntu.com/buildd/releases/noble/release-20251021/' + IMAGE
IMAGE_SHA256 = '796b92011ed33690930e37960ec3cfbbcd3e3ed569418354c870b1f0d5375dfd'
FUSE_URL = 'https://archive.ubuntu.com/ubuntu/pool/main/f/fuse3/'
FUSE_PACKAGES = {
    'libfuse3-3_3.14.0-5build1_amd64.deb': '3042159c6d7d4dcb3df9d49cd21e49ecb57f4ba8c4153a72102f512a4fc534a2',
    'libfuse3-dev_3.14.0-5build1_amd64.deb': 'cfa8460d23b5143d14bb336b3008784df72a5e9fc32057ec1dc85beadca9aecb',
}
PACKAGE = Path(__file__).resolve().parent
PATCH = PACKAGE.parents[1] / 'docs/evidence/fuse2fs-readonly-20261017/fuse2fs-readonly.patch'


def sha256(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(chunk)
    return checksum.hexdigest()


def verify(path, expected):
    if sha256(path) != expected:
        raise ValueError(f'SHA-256 mismatch for {path.name}')


def fetch(cache, name, url, expected, *, offline=False):
    path = cache / name
    if path.exists():
        verify(path, expected)
    elif offline:
        raise FileNotFoundError(f'Missing offline input: {path}')
    else:
        with tempfile.NamedTemporaryFile(dir=cache) as download:
            subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location', '--retry', '2',
                            '--proto', '=https', '--proto-redir', '=https', '--output', download.name, url],
                           check=True)
            verify(Path(download.name), expected)
            # The completed, verified download becomes visible in one step.
            try:
                os.link(download.name, path)
            except FileExistsError:
                verify(path, expected)
    return path


def build(site_config, output, cache, *, offline=False):
    release = json.loads((PACKAGE / 'release.json').read_text())
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.fuse2fs-build-') as temporary:
        work = Path(temporary)
        cache = cache or work / 'downloads'
        if not offline:
            cache.mkdir(parents=True, exist_ok=True)
        image = fetch(cache, IMAGE, IMAGE_URL, IMAGE_SHA256, offline=offline)
        source = fetch(cache, 'e2fsprogs.tar.gz',
                       'https://api.github.com/repos/tytso/e2fsprogs/tarball/' + release['source_commit'],
                       release['source_archive_sha256'], offline=offline)
        libraries = [fetch(cache, name, FUSE_URL + name, digest, offline=offline)
                     for name, digest in FUSE_PACKAGES.items()]

        root = work / 'root'
        root.mkdir()
        subprocess.run(['tar', '--extract', '--gzip', '--file', image, '--directory', root,
                        '--strip-components=1', '--no-same-owner', '--no-same-permissions',
                        '--exclude=chroot-autobuild/dev/*'], check=True)
        build_dir = work / 'build'
        build_dir.mkdir()
        payload = build_dir / 'payload'
        config = prepare.configuration(site_config.read_bytes(), install.PREFIX)
        for name, content in {'etc/apptainer.conf': config, **prepare.source_documents(source)}.items():
            path = payload / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            path.chmod(install.MODES[name])

        sandbox = ['bwrap', '--unshare-all', '--hostname', 'builder', '--die-with-parent', '--new-session', '--clearenv',
                   '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'LC_ALL', 'C',
                   '--setenv', 'TZ', 'UTC', '--setenv', 'HOME', '/build', '--setenv', 'SOURCE_DATE_EPOCH', '0',
                   '--ro-bind', root, '/', '--dev', '/dev', '--proc', '/proc',
                   '--bind', build_dir, '/build', '--chdir', '/build']
        for path in [source, PATCH, PACKAGE / 'compile.sh', *libraries]:
            (root / path.name).touch()
            sandbox.extend(['--ro-bind', path, '/' + path.name])
        subprocess.run([*sandbox, '/bin/sh', '/compile.sh', release['patched_source_sha256']], check=True)
        os.link(build_dir / 'candidate.tar.gz', output)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        'Requires Python 3, GNU tar and bubblewrap with user namespaces. curl downloads missing inputs. '
        'The archive contains the four deployment files under payload/.'))
    parser.add_argument('--site-config', type=Path, required=True, help='Apptainer configuration for this candidate')
    parser.add_argument('--cache', type=Path, help='reuse verified downloads')
    parser.add_argument('--offline', action='store_true', help='require all inputs in --cache without downloading')
    parser.add_argument('output', type=Path, help='new .tar.gz file on a filesystem with space to build')
    args = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        parser.error('the pinned builder requires x86_64 Linux')
    if args.offline and not args.cache:
        parser.error('--offline requires --cache')
    if args.output.exists():
        parser.error('the output file already exists')
    try:
        build(args.site_config, args.output.absolute(), args.cache.absolute() if args.cache else None,
              offline=args.offline)
    except (FileNotFoundError, ValueError) as error:
        parser.error(str(error))
    print(f'{sha256(args.output)}  {args.output}')


if __name__ == '__main__':
    main()
