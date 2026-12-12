#!/usr/bin/env python3
"""Build an offline ABACUS 3.10.1 LTS candidate, or verify a staged one.

Load the external MPI, ELPA, LibXC and BLAS environment first. Use a prepared
LTS checkout and the extracted inputs from abacus_dependencies.py. For CUDA,
also supply the toolkit, architecture and CAL-compatible math SDK roots.

  python3 controller/abacus_lts.py build SOURCE DEPS PREFIX --elpa ELPA
  python3 controller/abacus_lts.py verify PREFIX --elpa ELPA
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from abacus_dependencies import json_backend, load_lock
from abacus_features import check_dynamic, check_public_mode


FEATURES = ('ENABLE_MPI', 'USE_OPENMP', 'USE_ELPA', 'ENABLE_LCAO', 'ENABLE_LIBXC',
            'ENABLE_LIBRI', 'ENABLE_LIBCOMM', 'ENABLE_DEEPKS', 'ENABLE_RAPIDJSON',
            'ENABLE_FLOAT_FFTW', 'ENABLE_FFT_TWO_CENTER')


def verify(prefix, elpa, cal):
    binary = prefix / 'bin/abacus'
    for path in (prefix, *prefix.rglob('*')):
        check_public_mode(path, executable=path == binary)
    dynamic = subprocess.check_output(['readelf', '-dW', binary], text=True)
    check_dynamic(dynamic, binary, prefix, [elpa] + ([cal] if cal else []))
    report = subprocess.check_output(['ldd', binary], text=True)
    if 'not found' in report:
        raise ValueError('unresolved ABACUS shared library')
    required = {'libmpi': None, 'libxc': None, 'libelpa(?:_openmp)?': elpa,
                'libtorch_cpu': prefix / 'dependencies/libtorch/lib'}
    if cal:
        required.update(libcal=cal / 'lib', libcusolverMp=cal / 'lib')
    elif re.search(r'^\s*lib(?:cal|cusolverMp)\.so', report, re.M):
        raise ValueError('CUDA builds require --cal for verification')
    for name, root in required.items():
        match = re.search(rf'^\s*{name}\.so\S*\s+=>\s+(/.+?)\s+\(0x', report, re.M)
        if not match or (root and not Path(match[1]).resolve().is_relative_to(root)):
            raise ValueError(f'wrong or missing runtime library: {name}')
    version = subprocess.check_output([binary, '--version'], text=True, stderr=subprocess.STDOUT)
    if not re.search(r'\bABACUS version v3\.10\.1(?![\w.-])', version):
        raise ValueError('expected ABACUS version v3.10.1')


def build(args):
    prefix = args.prefix
    if prefix.exists() or prefix.is_symlink():
        raise ValueError(f'candidate prefix already exists: {prefix}')
    if os.environ.get('DESTDIR'):
        raise ValueError('unset DESTDIR before staging the candidate')
    if json_backend((args.source / 'CMakeLists.txt').read_text()) != 'rapidjson':
        raise ValueError('LTS requires RapidJSON')
    roots = {row['name']: args.dependencies / row['root'] for row in load_lock()['archives']}
    torch = roots['LibTorch']
    if '_GLIBCXX_USE_CXX11_ABI=1' not in (torch / 'share/cmake/Torch/TorchConfig.cmake').read_text():
        raise ValueError('expected C++11 ABI LibTorch')
    opts = dict(CMAKE_BUILD_TYPE='Release', CMAKE_CXX_COMPILER=args.cxx, CMAKE_CXX_STANDARD=17,
                BUILD_TESTING='OFF', GIT_SUBMODULE='OFF', COMMIT_INFO='OFF',
                FETCHCONTENT_FULLY_DISCONNECTED='ON', FETCHCONTENT_UPDATES_DISCONNECTED='ON',
                ENABLE_NATIVE_OPTIMIZATION='OFF', ELPA_DIR=args.elpa, LIBRI_DIR=roots['LibRI'],
                LIBCOMM_DIR=roots['LibComm'], CEREAL_INCLUDE_DIR=roots['cereal'] / 'include',
                libnpy_INCLUDE_DIR=roots['libnpy'] / 'include', Torch_DIR=torch / 'share/cmake/Torch',
                USE_CUDA='OFF', ENABLE_CUSOLVERMP='OFF', CMAKE_BUILD_WITH_INSTALL_RPATH='ON',
                CMAKE_INSTALL_RPATH='$ORIGIN/../dependencies/libtorch/lib')
    opts.update(dict.fromkeys(FEATURES, 'ON'))
    if args.cal:
        nvcc = args.cuda / 'bin/nvcc'
        for path in (nvcc, args.cal / 'include/cal.h', args.cal / 'lib/libcal.so',
                     args.cal / 'lib/libcusolverMp.so'):
            if not path.is_file() or not path.stat().st_size:
                raise ValueError(f'missing CUDA/CAL input: {path}')
        opts.update(USE_CUDA='ON', ENABLE_CUSOLVERMP='ON', CMAKE_CUDA_ARCHITECTURES=args.arch,
                    CMAKE_CUDA_COMPILER=nvcc, CUDAToolkit_ROOT=args.cuda, CAL_CUSOLVERMP_PATH=args.cal / 'lib',
                    CMAKE_CUDA_FLAGS=f'-I"{args.cal}/include"')
        opts['CMAKE_INSTALL_RPATH'] += f';{args.cal}/lib'

    with tempfile.TemporaryDirectory(dir=prefix.parent, prefix='.abacus-lts-') as tmp:
        work = Path(tmp)
        stage = work / 'runtime'
        # LTS needs the legacy include hint and a discoverable RapidJSON config.
        rapid = work / 'rapidjson'
        subprocess.run(['cmake', '-S', roots['RapidJSON'], '-B', rapid,
                        f'-DCMAKE_INSTALL_PREFIX={rapid}/install', '-DCMAKE_INSTALL_LIBDIR=lib',
                        '-DRAPIDJSON_BUILD_DOC=OFF', '-DRAPIDJSON_BUILD_TESTS=OFF',
                        '-DRAPIDJSON_BUILD_EXAMPLES=OFF'], check=True)
        subprocess.run(['cmake', '--install', rapid], check=True)
        opts['RapidJSON_DIR'] = rapid / 'install/lib/cmake/RapidJSON'
        opts['RapidJSON_INCLUDE_PATH'] = rapid / 'install/include'
        shutil.copyfile(rapid / 'CMakeFiles/RapidJSONConfig.cmake', opts['RapidJSON_DIR'] / 'RapidJSONConfig.cmake')

        obj = work / 'build'
        subprocess.run(['cmake', '-S', args.source, '-B', obj, f'-DCMAKE_INSTALL_PREFIX={stage}',
                        *(f'-D{k}={v}' for k, v in opts.items())], check=True)
        cache = set((obj / 'CMakeCache.txt').read_text().splitlines())
        for flag in (*FEATURES, 'USE_CUDA', 'ENABLE_CUSOLVERMP'):
            if f'{flag}:BOOL={opts[flag]}' not in cache:
                raise ValueError(f'LTS configuration did not select {flag}={opts[flag]}')
        subprocess.run(['cmake', '--build', obj, '--parallel', str(args.jobs)], check=True)
        subprocess.run(['cmake', '--install', obj], check=True)

        runtime = stage / 'dependencies/libtorch'
        (runtime / 'lib').mkdir(parents=True)
        for path in (torch / 'lib').glob('lib*.so*'):
            if path.name not in ('libjitbackend_test.so', 'libtorchbind_test.so'):
                shutil.copy2(path, runtime / 'lib')
        for name in ('build-hash', 'build-version'):
            shutil.copy2(torch / name, runtime)
        packages = ('LibTorch', 'LibRI', 'LibComm', 'RapidJSON', 'cereal', 'libnpy')
        for package in (args.source, *(roots[k] for k in packages)):
            for path in package.iterdir():
                if path.name.startswith(('LICENSE', 'COPYING', 'NOTICE')) and path.is_file():
                    folder = stage / 'share/licenses' / ('abacus' if package == args.source else package.name)
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, folder)
        for path in (stage, *stage.rglob('*')):
            if path.is_symlink():
                raise ValueError(f'unexpected runtime link: {path}')
            path.chmod(0o755 if path.is_dir() or path == stage / 'bin/abacus' else 0o644)
        verify(stage, args.elpa, args.cal)
        # Reserve the new name exclusively, including against an empty prefix
        # created by a second builder after the initial preflight.
        prefix.mkdir()
        reservation = prefix.stat()
        try:
            stage.rename(prefix)
        except OSError:
            # A failed rename may have taken effect on a remote filesystem.
            # Release only our empty reservation, never a published candidate.
            if prefix.exists() and os.path.samestat(reservation, prefix.lstat()):
                prefix.rmdir()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)

    def root(value):
        return Path(value).resolve()

    builder = commands.add_parser('build')
    builder.add_argument('source', type=root)
    builder.add_argument('dependencies', type=root)
    builder.add_argument('--jobs', type=int, default=1)
    builder.add_argument('--cxx', default='mpicxx')
    builder.add_argument('--cuda', type=root)
    builder.add_argument('--arch', type=int)
    for command in (builder, commands.add_parser('verify')):
        command.add_argument('prefix', type=lambda path: Path(path).absolute())
        command.add_argument('--elpa', type=root, required=True)
        command.add_argument('--cal', type=root, help='math SDK containing CAL and cuSOLVERMp')
    args = parser.parse_args()
    try:
        if args.command == 'build':
            gpu = (args.cuda, args.cal, args.arch)
            if args.jobs < 1 or (args.arch is not None and args.arch < 1):
                parser.error('--jobs and --arch must be positive')
            if any(gpu) and not all(gpu):
                parser.error('--cuda, --cal and --arch must be specified together')
            build(args)
        else:
            verify(args.prefix, args.elpa, args.cal)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    print(f'ABACUS LTS runtime verified: {args.prefix}')


if __name__ == '__main__':
    main()
