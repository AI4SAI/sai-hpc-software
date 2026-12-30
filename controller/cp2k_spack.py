#!/usr/bin/env python3
"""Describe pins and paths for the future CP2K Spack dependency build.

This module deliberately only describes the dependency resolver.  It does not
silently turn the existing CP2K toolchain into Spack externals: every external
path is explicit. This is a preparation manifest, NOT spack.yaml or a concrete
dependency lockfile. No existing build workflow consumes it yet. Install and
staging paths are container paths; the host cache holds archives only.
"""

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


# CP2K's required angular-momentum library, pinned by upstream toolchain.
WIGNERNJ_ARCHIVE = 'libwignernj-0.8.0.tar.gz'
WIGNERNJ_SHA256 = '7220cea92652040d6456aba92ff151124d9c69ce8695840490c18dd25a0da80c'
TBLITE_RELEASE_ARCHIVE = 'tblite-0.6.0.tar.xz'
TBLITE_RELEASE_SHA256 = '372281aedb89234168d00eb691addb303197a9462a9c55d145c835f2cf5e8b42'
TBLITE_DEVELOPMENT_ARCHIVE = 'tblite-0.8.0.tar.xz'
TBLITE_DEVELOPMENT_SHA256 = '2d00fd612b3fcbb69365de53577080457ceae221cd151be52e7a9977b4832ad3'
ELPA_ARCHIVE = 'elpa-2026.02.002.tar.gz'
ELPA_SHA256 = '02e3c59fec53cd8eb66a4cc15fa4fbf190cf9654227223fb8ad55713e9427932'
LIBXC_ARCHIVE = 'libxc-7.1.2.tar.bz2'
LIBXC_SHA256 = '3915fac94416e4c415534223ea492ad2663f928acf27e98662c861b094a6c306'
LIBXC_721_ARCHIVE = 'libxc-7.2.1.tar.bz2'
LIBXC_721_SHA256 = 'fc85672f1bc617152075732e64590fc5120526d726a4aa9b6b8489a341783455'
LIBXC_DEVELOPMENT_ARCHIVE = 'libxc-7.2.2.tar.bz2'
LIBXC_DEVELOPMENT_SHA256 = '7d9fc75332ffa9684f1fcfcaf2315086d20300fc9de49a86dcc4766dea158d1c'
LIBXS_ARCHIVE = 'libxs-cc9188a.tar.gz'
LIBXS_SHA256 = 'df7ce1ea8087663cff31e0ac9d018b8406d4489bd86f2923bf27147de62f33e5'
LIBXS_URL = 'https://codeload.github.com/hfp/libxs/tar.gz/cc9188a'
LIBXS_DEVELOPMENT_ARCHIVE = 'libxs-de26d29.tar.gz'
LIBXS_DEVELOPMENT_SHA256 = 'f5d558a4d490ffa9aad0cb842b1eaedb0801a681b99c953b9aa0c7fd66385f63'
LIBXS_DEVELOPMENT_URL = 'https://codeload.github.com/hfp/libxs/tar.gz/de26d29'


XS_PINS = {
    'libxs': {
        '1.0.0': 'de26f50cb986a2f0e4f92c0eb489d40a44f7e4c5acd22751a6cfa2829dabd04d',
        '930a2c4': '552f9dd5af66b593d81aeb5aeb8acedba01943ae8d0c1bc036ea79f5fa591e88',
        'cc9188a': LIBXS_SHA256, 'de26d29': LIBXS_DEVELOPMENT_SHA256,
        '2.0.0': '757009121d657c4db2f990a7daf960a4667766d07cf0935c958eaa470165c281',
    },
    'libxstream': {
        '2.0.0': 'd36897a661b9d164f0d86e7f2cee60401fafe8005715239547505e68cab1e03c',
    },
}


def toolchain_pin(package, text):
    def literal(field):
        key = package + '_' + field
        lines = [line.strip() for line in text.splitlines()
                 if re.search(r'\b' + key + r'\s*\+?=', line) and not line.lstrip().startswith('#')]
        match = len(lines) == 1 and re.fullmatch(key + r'="([^"]+)"', lines[0])
        return match[1] if match else ''

    version, digest = literal('ver'), literal('sha256')
    known = XS_PINS[package].get(version)
    if (not re.fullmatch(r'[0-9a-f]{64}', digest) or
            (known != digest if known else not re.fullmatch(r'[2-9][0-9]*\.[0-9]+\.[0-9]+', version))):
        raise ValueError('unsupported or missing CP2K LibXS declaration for ' + package)
    return version, digest


def xs_updates(repository, commit):
    from source_cache import git, sha
    updates = []
    for package in XS_PINS:
        path = 'tools/toolchain/scripts/stage4/install_' + package + '.sh'
        version, digest = toolchain_pin(package, git(repository, 'show', sha(commit) + ':' + path))
        if version != '1.0.0':
            updates.append((f'{package}-{version}.tar.gz', digest))
        if version in ('1.0.0', '930a2c4', 'cc9188a', 'de26d29'):
            break  # Pre-7101 builds only consume LibXS.
    return updates


def source_updates(xs=None):
    if xs is None:
        xs = ((LIBXS_ARCHIVE, LIBXS_SHA256), (LIBXS_DEVELOPMENT_ARCHIVE, LIBXS_DEVELOPMENT_SHA256))
    return ((WIGNERNJ_ARCHIVE, WIGNERNJ_SHA256),
            (TBLITE_RELEASE_ARCHIVE, TBLITE_RELEASE_SHA256),
            (TBLITE_DEVELOPMENT_ARCHIVE, TBLITE_DEVELOPMENT_SHA256),
            (ELPA_ARCHIVE, ELPA_SHA256), (LIBXC_ARCHIVE, LIBXC_SHA256),
            (LIBXC_721_ARCHIVE, LIBXC_721_SHA256),
            (LIBXC_DEVELOPMENT_ARCHIVE, LIBXC_DEVELOPMENT_SHA256), *xs)


def cache_source_update(archive, digest):
    import hashlib
    import urllib.request
    archive.parent.mkdir(parents=True, exist_ok=True)
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
        urls = {LIBXS_ARCHIVE: LIBXS_URL, LIBXS_DEVELOPMENT_ARCHIVE: LIBXS_DEVELOPMENT_URL}
        url = urls.get(archive.name, 'https://www.cp2k.org/static/downloads/' + archive.name)
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('CP2K source checksum mismatch: ' + archive.name)
        archive.write_bytes(data)
    return archive


def cache_source_updates(destination):
    return [cache_source_update(Path(destination) / name, digest) for name, digest in source_updates()]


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
    if sys.argv[1:2] == ['xs-updates']:
        print(json.dumps(xs_updates(*sys.argv[2:])))
        return 0
    if sys.argv[1:2] == ['xs-pin']:
        package, script = sys.argv[2:]
        print(*toolchain_pin(package, Path(script).read_text()))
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
