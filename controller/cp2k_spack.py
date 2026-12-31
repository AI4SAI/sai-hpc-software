#!/usr/bin/env python3
"""Resolve source archives from pinned CP2K installers and configure Spack."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

SPACK_COMMIT = "3e19345b6e12f5ff1b874f4059622fc6a1fd804a"
PACKAGES_COMMIT = "535022224b610cb07dcbf63cef5bd68c6a2aae24"
SPACK_SHA256 = "a4bbe032981461ac166b3acc10f5f38bbb34e804695478de6a2e1d11955f8d58"
PACKAGES_SHA256 = "f6f827ead872ce90c9c382f5a47043d79369c2a29cf18ca769f01fa9b8e65590"
GCC_VERSION = "14.3.0"
GCC_PREFIX = "/opt/devtools/gcc/" + GCC_VERSION

TARGETS = {
    "DSPRHBM": {"isa": "avx512", "cuda": False, "compiler": GCC_PREFIX},
    "4V100": {"isa": "avx512", "cuda": True, "compiler": GCC_PREFIX},
    "16V100": {"isa": "avx2", "cuda": True, "compiler": GCC_PREFIX},
    "8V100V0": {"isa": "avx2", "cuda": True, "compiler": GCC_PREFIX},
}


# Read the pinned tree without evaluating shell declarations on the runner.
ARCHIVES = {
    'libxc': 'tar.bz2', 'libxs': 'tar.gz', 'libxstream': 'tar.gz',
    'elpa': 'tar.gz', 'libwignernj': 'tar.gz', 'tblite': 'tar.xz',
}
SITE_LIBXC = ('7.0.0', 'e9ae69f8966d8de6b7585abd9fab588794ada1fab8f689337959a35abbf9527d')


def toolchain_pin(package, text):
    def literal(field):
        key = re.escape(package + '_' + field)
        lines = [line for line in text.splitlines() if not line.lstrip().startswith('#')
                 and re.search(r'\b' + key + r'\s*\+?=', line)]
        match = len(lines) == 1 and re.fullmatch(
            r'\s*(?:export\s+)?' + key + r"""=(["']?)([A-Za-z0-9][A-Za-z0-9_.+-]*)\1(?:\s+#.*)?\s*""", lines[0])
        if not match:
            raise ValueError('missing or ambiguous CP2K declaration: ' + key)
        return match[2]

    version, digest = literal('ver'), literal('sha256').lower()
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('invalid CP2K SHA-256 for ' + package)
    return version, digest


def installer(package, paths):
    matches = [path for path in paths if Path(path).name == f'install_{package}.sh']
    if not matches and package in ('libxstream', 'libwignernj'):
        return None
    if len(matches) != 1:
        raise ValueError('expected one CP2K installer for ' + package)
    return matches[0]


def source_updates(repository, commit):
    from source_cache import git, sha
    sha(commit)
    paths = git(repository, 'ls-tree', '-r', '--name-only', commit, 'tools/toolchain/scripts').splitlines()
    updates = []
    for package, suffix in ARCHIVES.items():
        script = installer(package, paths)
        if script is None:
            continue
        version, digest = toolchain_pin(package, git(repository, 'show', commit + ':' + script))
        if package == 'libxc' and (version, digest) == SITE_LIBXC:
            continue
        updates.append((f'{package}-{version}.{suffix}', digest))
    return updates


def archive_urls(name):
    mirror = 'https://www.cp2k.org/static/downloads/' + name
    if name.startswith('libxc-'):
        version = name[len('libxc-'):-len('.tar.bz2')]
        return [f'https://gitlab.com/libxc/libxc/-/archive/{version}/{name}', mirror]
    if name.startswith(('libxs-', 'libxstream-')):
        package, version = name.removesuffix('.tar.gz').split('-', 1)
        return [mirror, f'https://codeload.github.com/hfp/{package}/tar.gz/{version}']
    return [mirror]


def cache_source_update(archive, digest):
    import http.client
    import tempfile
    import time
    import urllib.request
    from source_cache import checksum
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.is_file() and checksum(archive) == digest:
        return archive
    urls = archive_urls(archive.name)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urls[attempt % len(urls)], timeout=90) as response:
                data = response.read()
            break
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('CP2K source checksum mismatch: ' + archive.name)
    with tempfile.TemporaryDirectory(dir=archive.parent) as directory:
        staged = Path(directory) / archive.name
        staged.write_bytes(data)
        staged.replace(archive)
    return archive


def cache_roots(cache: Path, partition: str) -> dict[str, Path]:
    if partition not in TARGETS:
        raise ValueError(f"unsupported CP2K Spack partition: {partition}")
    root = Path(cache)
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError("cache path must be absolute and contain no symlinks or traversal")
    return {
        "root": root,
        "sources": root / "sources",
        "buildcache": root / "buildcache" / partition,
    }


def validate_cache(cache: Path, partition: str, *, require_archives: bool = False) -> dict[str, str]:
    roots = cache_roots(cache, partition)
    for key in ("sources", "buildcache"):
        path = roots[key]
        if path.resolve() != path or (path.exists() and not path.is_dir()):
            raise ValueError(f"Spack cache path is not a directory: {path}")
    if require_archives:
        for name, digest in (("spack.tar.gz", SPACK_SHA256), ("packages.tar.gz", PACKAGES_SHA256)):
            archive = roots["sources"] / name
            if archive.is_symlink() or not archive.is_file():
                raise ValueError(f"missing pinned Spack archive: {archive}")
            checksum = hashlib.sha256()
            with archive.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    checksum.update(block)
            if checksum.hexdigest() != digest:
                raise ValueError(f"checksum mismatch: {archive}")
    return {key: str(value) for key, value in roots.items()}


def validated_prefix(partition: str, install_prefix=None, *, app_only=False) -> str:
    """Preserve historical pilots, but require /opt/apps for new app stages."""
    if partition not in TARGETS:
        raise ValueError('unsupported CP2K Spack partition')
    prefix = (f'/opt/software/cp2k/development/spack-native-probe/{partition}'
              if install_prefix is None else str(install_prefix))
    pattern = (r'/opt/(?:software/cp2k/(?:development|prerelease|release)/|'
               r'apps/cp2k/cp2k-(?:development|prerelease|release)-)'
               r'[A-Za-z0-9][A-Za-z0-9_.-]*/' + re.escape(partition))
    if not re.fullmatch(pattern, prefix) or (app_only and not prefix.startswith('/opt/apps/cp2k/')):
        raise ValueError("Spack store must be inside this partition's canonical CP2K prefix")
    return prefix


def config(partition: str, cache: Path, *, install_prefix: Path, layout='private') -> dict:
    roots = cache_roots(cache, partition)
    target = TARGETS[partition]
    compiler = target["compiler"]
    from cp2k_spack_store import validate_layout, store_config
    prefix = validate_layout(partition, install_prefix, layout)
    store = (store_config() if layout == 'devtools' else {
        'root': prefix + '/dependencies/spack', 'projections': {
            'all': '{architecture.platform}-{architecture.target}/{name}-{version}-{hash}'}})
    return {
        "schema": 1,
        "status": "preparation-only-not-concretized",
        "spack_commit": SPACK_COMMIT,
        "packages_commit": PACKAGES_COMMIT,
        "partition": partition,
        "archives": {
            "spack": {"url": "https://api.github.com/repos/spack/spack/tarball/" + SPACK_COMMIT,
                      "sha256": SPACK_SHA256},
            "packages": {"url": "https://api.github.com/repos/spack/spack-packages/tarball/" + PACKAGES_COMMIT,
                         "sha256": PACKAGES_SHA256}},
        "host_cache": {key: str(value) for key, value in roots.items()},
        "container": {
        "repos": {"builtin": "/workspace/spack-packages/repos/spack_repo/builtin"},
        "config": {"install_tree": store, "source_cache": "/workspace/spack-source-cache", "build_stage": ["/workspace/spack-stage"]},
        "bootstrap": {"enable": False},
        "spack_root": "/workspace/spack"},
        "compiler": {"spec": "gcc@" + GCC_VERSION + " languages='c,c++,fortran'", "prefix": compiler,
                     "cc": str(Path(compiler) / "bin/gcc"), "cxx": str(Path(compiler) / "bin/g++"),
                     "fortran": str(Path(compiler) / "bin/gfortran")},
        "cuda": target["cuda"],
        "isa": target["isa"],
    }


def write_config(output: Path, value: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as stream:
        stream.write(json.dumps(value, indent=2, sort_keys=True) + "\n")


def main() -> int:
    if sys.argv[1:2] == ['source-updates']:
        print(json.dumps(source_updates(*sys.argv[2:])))
        return 0
    if sys.argv[1:2] == ['pin']:
        package, source = sys.argv[2:]
        base = Path(source) / 'tools/toolchain/scripts'
        script = installer(package, base.rglob(f'install_{package}.sh'))
        if script is None:
            print()  # A successful empty read distinguishes optional absence from an invalid pin.
        else:
            pin = toolchain_pin(package, script.read_text())
            provider = 'site' if package == 'libxc' and pin == SITE_LIBXC else 'private'
            print(*pin, provider, script)
        return 0
    parser = argparse.ArgumentParser()
    parser.add_argument("partition", choices=sorted(TARGETS))
    parser.add_argument("cache", type=Path)
    parser.add_argument("--install-prefix", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--require-archives", action="store_true")
    args = parser.parse_args()
    validate_cache(args.cache, args.partition, require_archives=args.require_archives)
    write_config(args.output, config(args.partition, args.cache,
                                     install_prefix=args.install_prefix))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
