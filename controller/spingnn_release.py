#!/usr/bin/env python3
"""Prepare a local SpinGNN2 runtime without scheduling or installing system software.

Use 'inputs' to list the exact upstream URLs and archive names for a target.
Build from those archives with 'build CACHE PREFIX [--lammps REPOSITORY]'.
The optional LAMMPS repository must include the upstream annotated release tag.
Use 'fixture PREFIX OUTPUT' in the upstream training environment with pytest, then
'check PREFIX FIXTURE OUTPUT' in an inference environment with NumPy and SciPy.
Use 'pack PREFIX RESULT OUTPUT.tar.gz' to archive a checked native candidate.
Requires readelf and, for removing build-specific loader paths, chrpath or patchelf.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

from source_cache import checksum, git
import spingnn_science as science

RELEASE = '2f4e7ca93e64b7113df1a9e9eafae4c1dc8279ec'
# The formal release predates upstream Volta support. Never patch or relabel it.
VOLTA = '711e251c0327dac329ba3937c589d83b5452cb0a'
LAMMPS = '098ffdefa525cabc82272925de02e9884f58c657'
TAG = 'stable_30Sep2026_update1'
ARCHES = {'sm70': 'VOLTA70', 'sm80': 'AMPERE80', 'sm86': 'AMPERE86',
          'sm89': 'ADA89', 'sm90': 'HOPPER90', 'sm120': 'BLACKWELL120'}


def identity(target):
    if target not in ('cpu', *ARCHES):
        raise ValueError('unsupported SpinGNN2 target')
    volta = target == 'sm70'
    return dict(target=target, source_commit=VOLTA if volta else RELEASE,
                source_ref='upstream-711e251c' if volta else 'v2.0.0',
                backend='cpu' if target == 'cpu' else 'cuda')


def inputs(target):
    commit = identity(target)['source_commit']
    return {
        'spingnn-' + commit + '.tar.gz': (
            'https://api.github.com/repos/Hyyu-Lab/SpinGNN/tarball/' + commit,
            '511311acf8e998e341d4b377c5995ceadb87ea21851347765c145e3126f6b513' if commit == VOLTA else
            '68c29ccfa9e48c8bc9a85514aae490efb5a71540f02f37a437e8aa1abd2d834d'),
        'kokkos.tar.gz': ('https://codeload.github.com/kokkos/kokkos/tar.gz/refs/tags/4.7.02',
                          'de8a1a137cf2110d391a21454406f4f5ea367c7610b540a3961f7bf1246b4ff8'),
        'json.tar.gz': ('https://codeload.github.com/nlohmann/json/tar.gz/refs/tags/v3.11.3',
                        '0d8ef5af7f9794e3263480193c491549b2ba6cc74bb018906202ada498a79406'),
    }


def prepare(cache, work, target):
    archives = inputs(target)
    for name, (_, digest) in archives.items():
        if checksum(cache / name) != digest:
            raise ValueError(f'changed input: {name}')
    for name in archives:
        with tarfile.open(cache / name) as archive:
            archive.extractall(work, filter='data')
    return next(work.glob('Hyyu-Lab-SpinGNN-*'))


def build_native(args, work, src, prefix):
    obj = work / 'native'
    command = [sys.executable, src / 'tools/native/build_native.py', '--build-dir', obj,
               '--kokkos-source', work / 'kokkos-4.7.02', '--json-source', work / 'json-3.11.3',
               '--backend', identity(args.target)['backend'], '--jobs', str(args.jobs),
               '--cxx', shutil.which(os.environ.get('CXX', 'g++')) or 'g++']
    if args.target != 'cpu':
        command.extend(['--arch', args.target, '--cuda-root', args.cuda])
    elif args.mkl:
        command.extend(['--mkl-root', args.mkl])
    subprocess.run(command, check=True)
    subprocess.run(['cmake', '-S', src / 'libspingnn2', '-B', obj,
                    f'-DCMAKE_INSTALL_PREFIX={prefix}', '-DCMAKE_INSTALL_LIBDIR=lib'], check=True)
    subprocess.run(['cmake', '--build', obj, '--target', 'spingnn2', '--parallel', str(args.jobs)], check=True)
    subprocess.run(['cmake', '--install', obj], check=True)
    shutil.copytree(src / 'src/spingnn2', prefix / 'python/spingnn2')
    shutil.copytree(src / 'LICENSES', prefix / 'share/doc/spingnn2/LICENSES', dirs_exist_ok=True)
    shutil.copy2(src / 'LICENSES.md', prefix / 'share/doc/spingnn2')


def build_lammps(args, work, src, prefix):
    if (git(args.lammps, 'rev-parse', 'refs/tags/' + TAG) != '17ea1b9effad496ec60d0f079e8b0aaa4c5b6d89'
            or git(args.lammps, 'rev-parse', TAG + '^{commit}') != LAMMPS):
        raise ValueError('LAMMPS tag or commit differs from the supported upstream release')
    overlay, obj = work / 'overlay', work / 'lammps'
    subprocess.run([sys.executable, src / 'lammps_spingnn2/apply.py', '--upstream', args.lammps,
                    '--destination', overlay], check=True)
    gpu = args.target != 'cpu'
    flags = ['-DKokkos_ENABLE_CUDA=OFF', '-DPKG_OPENMP=ON']
    if gpu:
        flags = ['-DKokkos_ENABLE_CUDA=ON', f'-DKokkos_ARCH_{ARCHES[args.target]}=ON',
                 '-DKokkos_ENABLE_CUDA_LAMBDA=ON', '-DPKG_OPENMP=OFF',
                 f'-DCMAKE_CXX_COMPILER={overlay}/lib/kokkos/bin/nvcc_wrapper',
                 f'-DCUDAToolkit_ROOT={args.cuda}',
                 f'-DCMAKE_USER_MAKE_RULES_OVERRIDE_CXX={src}/lammps_spingnn2/cmake/cuda-cxx20.cmake']
    subprocess.run(['cmake', '-S', overlay / 'cmake', '-B', obj, '-DCMAKE_BUILD_TYPE=Release',
                    '-DBUILD_MPI=ON', '-DBUILD_OMP=ON', '-DPKG_SPIN=ON', '-DPKG_KOKKOS=ON',
                    '-DKokkos_ENABLE_OPENMP=ON', '-DCMAKE_CXX_STANDARD=20', '-DLAMMPS_MACHINE=spingnn2',
                    f'-DCMAKE_PREFIX_PATH={prefix}', f'-DCMAKE_INSTALL_PREFIX={prefix}',
                    '-DCMAKE_INSTALL_LIBDIR=lib', '-DCMAKE_INSTALL_RPATH=$ORIGIN/../lib',
                    '-DBUILD_SHARED_LIBS=OFF', '-DFETCHCONTENT_FULLY_DISCONNECTED=ON', *flags], check=True)
    subprocess.run(['cmake', '--build', obj, '--target', 'lmp', '--parallel', str(args.jobs)], check=True)
    subprocess.run(['cmake', '--install', obj, '--component', 'spingnn2_runtime'], check=True)
    link = prefix / 'bin/lmp'
    if not os.path.lexists(link):
        link.symlink_to('lmp_spingnn2')
    shutil.copyfile(overlay / 'LICENSE', prefix / 'share/doc/spingnn2/LAMMPS-LICENSE')
    with tarfile.open(prefix / 'share/source/lammps-overlay.tar.gz', 'w:gz') as archive:
        for path in sorted(overlay.iterdir()):
            if path.name != '.git':
                archive.add(path, arcname=path.name, filter=portable_owner)


def portable_owner(member):
    member.uid = member.gid = 0
    member.uname = member.gname = ''
    return member


def loader_paths(path):
    report = subprocess.check_output(['readelf', '-dW', path], text=True,
                                     env=dict(os.environ, LC_ALL='C'))
    return re.findall(r'\((?:RPATH|RUNPATH)\).*?\[(.*?)\]', report)


def relocate(path, allowed):
    paths = loader_paths(path)
    if not paths or paths == [allowed]:
        return
    # Only touch staged files. Preserve the relative entry, never host library roots.
    if len(paths) == 1 and allowed in paths[0].split(':') and shutil.which('chrpath'):
        command = ['chrpath', '-r', allowed]
    else:
        command = ['patchelf', '--set-rpath', allowed]
    subprocess.run([*command, path], check=True, capture_output=True)
    if loader_paths(path) != [allowed]:
        raise ValueError(f'could not relocate {path.name}')


def verify_archive(path):
    """Inspect every regular ELF in the finished tarball, including optional helpers."""
    with tarfile.open(path, 'r:gz') as archive, tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        elf = Path(tmp) / 'member'
        for member in archive:
            if not member.isfile():
                continue
            with archive.extractfile(member) as stream:
                magic = stream.read(4)
                if magic != b'\x7fELF':
                    continue
                with elf.open('wb') as output:
                    output.write(magic)
                    shutil.copyfileobj(stream, output)
            relative = Path(member.name).parts[1:]
            allowed = '$ORIGIN/../lib' if relative == ('bin', 'lmp_spingnn2') else '$ORIGIN'
            paths = loader_paths(elf)
            if paths and paths != [allowed]:
                raise ValueError(f'nonportable runtime search path in {member.name}')


def build(args):
    if (args.target != 'cpu') != bool(args.cuda) or (args.cuda and args.mkl):
        raise ValueError('CUDA targets require --cuda, CPU accepts optional --mkl')
    if args.jobs < 1 or os.environ.get('DESTDIR'):
        raise ValueError('use positive parallelism and unset DESTDIR')
    if os.path.lexists(args.prefix):
        raise FileExistsError(args.prefix)
    with tempfile.TemporaryDirectory(dir=args.prefix.parent) as temporary:
        work = Path(temporary)
        src = prepare(args.cache, work, args.target)
        stage = work / 'candidate'
        sdk = work / 'sdk'
        sources = stage / 'share/source'
        sources.mkdir(parents=True)
        for name in inputs(args.target):
            shutil.copyfile(args.cache / name, sources / name)
        build_native(args, work, src, sdk)
        info = identity(args.target)
        if args.lammps:
            (sdk / 'share/source').mkdir()
            build_lammps(args, work, src, sdk)
            (sdk / 'share/source/lammps-overlay.tar.gz').rename(sources / 'lammps-overlay.tar.gz')
            (stage / 'bin').mkdir()
            for name in ('lmp_spingnn2', 'lmp'):
                (sdk / 'bin' / name).rename(stage / 'bin' / name)
            info['lammps_commit'] = LAMMPS
        # Keep build-tree CMake exports and static Kokkos tools in the SDK.
        (sdk / 'share/doc').rename(stage / 'share/doc')
        (sdk / 'python').rename(stage / 'python')
        (stage / 'lib').mkdir()
        for path in (sdk / 'lib').glob('libspingnn2*.so*'):
            path.rename(stage / 'lib' / path.name)
        for library in (stage / 'lib').iterdir():
            if not library.is_symlink():
                relocate(library, '$ORIGIN')
        if args.lammps:
            relocate(stage / 'bin/lmp_spingnn2', '$ORIGIN/../lib')
        info['library'] = checksum(stage / 'lib/libspingnn2.so.1')
        (stage / 'share/spingnn.json').write_text(json.dumps(info, sort_keys=True) + '\n')
        verify_runtime(stage, require_lammps=bool(args.lammps))
        args.prefix.mkdir()
        stage.rename(args.prefix)


def verify_runtime(prefix, require_lammps):
    info = json.loads((prefix / 'share/spingnn.json').read_text())
    for key, value in identity(info['target']).items():
        if info[key] != value:
            raise ValueError(f'candidate {key} differs from the selected source')
    library = prefix / 'lib/libspingnn2.so.1'
    if info['library'] != checksum(library):
        raise ValueError('candidate shared library changed')
    artifacts = [library]
    if require_lammps:
        binary = prefix / 'bin/lmp_spingnn2'
        link = prefix / 'bin/lmp'
        if (info.get('lammps_commit') != LAMMPS or not binary.is_file() or binary.is_symlink()
                or not link.is_symlink() or os.readlink(link) != binary.name):
            raise ValueError('expected the supported LAMMPS overlay and relative lmp link')
        artifacts.append(binary)
    for path in artifacts:
        report = subprocess.check_output(['ldd', path], text=True)
        if path != library:
            loaded = re.search(r'^\s*libspingnn2\.so\.1\s+=>\s+(/.+?)\s+\(0x', report, re.M)
            if not loaded or Path(loaded[1]).resolve() != library.resolve():
                raise ValueError('LAMMPS must load the candidate SpinGNN2 library')
        unsupported = ['not found', 'libtorch', 'libc10']
        if info['backend'] == 'cpu':
            unsupported.append('libcuda')
        if any(name in report.lower() for name in unsupported):
            raise ValueError(f'incompatible shared library dependency in {path.name}')
    return info


def inventory(prefix):
    """Compare the candidate used for science with the files being handed off."""
    digest = hashlib.sha256()
    for path in sorted(prefix.rglob('*')):
        if path.is_symlink():
            if os.path.isabs(os.readlink(path)) or not path.resolve(strict=True).is_relative_to(prefix):
                raise ValueError(f'unexpected external link: {path.name}')
            value = ('link', os.readlink(path))
        elif path.is_file():
            value = ('file', checksum(path))
        elif path.is_dir():
            value = ('directory',)
        else:
            raise ValueError(f'unexpected file type: {path.name}')
        digest.update(json.dumps([str(path.relative_to(prefix)), path.lstat().st_mode, *value]).encode())
    return digest.hexdigest()


def check(prefix, fixture, out):
    info = verify_runtime(prefix, require_lammps=True)
    before = inventory(prefix)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', OMP_NUM_THREADS='2',
               MKL_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')
    env.pop('PYTHONPATH', None)
    command = [sys.executable, '-B', Path(science.__file__).resolve(), prefix, fixture, out]
    if info['backend'] == 'cuda':
        trace = out / 'trace'
        command = ['nsys', 'profile', '--trace=cuda,nvtx', '--sample=none', '--cpuctxsw=none',
                   '--output', trace, *command]
    subprocess.run(command, check=True, env=env)
    checked = dict(inventory=before, science=checksum(out / 'science.json'))
    if info['backend'] == 'cuda':
        stats = subprocess.check_output(['nsys', 'stats', '--report', 'cuda_gpu_kern_sum',
                                         '--format', 'csv', out / 'trace.nsys-rep'])
        science.verify_trace(stats.decode())
        (out / 'kernels.csv').write_bytes(stats)
        checked['kernels'] = hashlib.sha256(stats).hexdigest()
    if before != inventory(prefix):
        raise ValueError('candidate changed while running science')
    (out / 'checked.json').write_text(json.dumps(checked))


def pack(prefix, result, output):
    info = verify_runtime(prefix, require_lammps=True)
    if output.resolve().is_relative_to(prefix):
        raise ValueError('keep the archive outside the candidate')
    checked = json.loads((result / 'checked.json').read_text())
    report = (result / 'science.json').read_bytes()
    current = dict(inventory=inventory(prefix), science=hashlib.sha256(report).hexdigest())
    if info['backend'] == 'cuda':
        stats = (result / 'kernels.csv').read_bytes()
        current['kernels'] = hashlib.sha256(stats).hexdigest()
    if checked != current:
        raise ValueError('candidate or scientific results changed')
    science.validate(json.loads(report))
    if info['backend'] == 'cuda':
        science.verify_trace(stats.decode())
    name = f"spingnn2-{info['source_ref']}-{info['target']}"
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        path = Path(tmp) / 'candidate.tar.gz'
        with tarfile.open(path, 'w:gz') as archive:
            archive.add(prefix, arcname=name, filter=portable_owner)
        verify_archive(path)
        if checked['inventory'] != inventory(prefix):
            raise ValueError('candidate changed while packaging')
        os.link(path, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    sources = sub.add_parser('inputs')
    builder = sub.add_parser('build')
    for command in (sources, builder):
        command.add_argument('--target', choices=('cpu', *ARCHES), default='cpu')
    builder.add_argument('cache', type=Path)
    builder.add_argument('prefix', type=Path)
    builder.add_argument('--lammps', type=Path)
    builder.add_argument('--cuda', type=Path)
    builder.add_argument('--mkl', type=Path)
    builder.add_argument('--jobs', type=int, default=2)
    for name in ('fixture', 'check', 'pack'):
        command = sub.add_parser(name)
        command.add_argument('prefix', type=Path)
        if name == 'check':
            command.add_argument('fixture', type=Path)
        if name == 'pack':
            command.add_argument('result', type=Path)
        command.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'inputs':
            print(json.dumps(inputs(args.target), indent=2))
        elif args.command == 'build':
            args.prefix = args.prefix.absolute()
            build(args)
        elif args.command == 'pack':
            pack(args.prefix.resolve(), args.result, args.output)
        else:
            prefix = args.prefix.resolve()
            out = args.output.resolve()
            if out.is_relative_to(prefix):
                raise ValueError('keep the results outside the candidate')
            out.mkdir(mode=0o700)
            if args.command == 'check':
                check(prefix, args.fixture.resolve(), out)
            else:
                info = verify_runtime(prefix, require_lammps=False)
                with tempfile.TemporaryDirectory(dir=out.parent) as work:
                    src = prepare(prefix / 'share/source', Path(work), info['target'])
                    science.fixture(src, info, out)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
