#!/usr/bin/env python3
"""Copy prepared solver libraries into their site prefixes and configure modules."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

PACKAGE = Path(__file__).resolve().parent
CUDA_PREFIX = Path('/opt/devtools/nvidia/cuda-12.9.1')
MKL_PREFIX = Path('/opt/devtools/intel/oneapi/mkl/2024.2')
PREFIXES = {
    'cudss': Path('/opt/devtools/nvidia/cudss/1.0.0.35/cuda12'),
    'pypardiso': MKL_PREFIX / 'python/pypardiso-0.4.7',
    'mumps': Path('/opt/apps/MUMPS/5.9.2'),
}
MODULES = {
    'cudss': Path('/opt/modules/modulefiles/devtools/cuda/12.9.1'),
    'pypardiso': Path('/opt/modules/modulefiles/devtools/intel/mkl/2024.2'),
    'mumps': Path('/opt/modules/modulefiles/apps/MUMPS/5.9.2'),
}
MPI_MODULE = 'openmpi/4.1.6-cuda12.4'
DEPENDENCIES = ('intel/compiler-rt/2024.2.1', 'intel/tbb/2021.13', 'intel/mkl/2024.2', MPI_MODULE)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checksum(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def shared_permissions(path, mode, *, directory=False):
    required = 0o555 if directory else 0o444
    if mode & required != required or mode & 0o022:
        kind = 'directory' if directory else 'module file'
        access = 'readable and traversable' if directory else 'readable'
        raise ValueError(f'Unsafe shared {kind} permissions: {path} '
                         f'(mode {stat.S_IMODE(mode):04o}); must be {access} by all users '
                         'and not writable by group or others.')


def inventory(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f'Expected a real payload directory: {root}')
    root = root.resolve()
    shared_permissions(root, root.stat().st_mode, directory=True)
    result = {}
    for path in sorted(root.rglob('*')):
        name, mode = path.relative_to(root).as_posix(), path.lstat().st_mode
        if stat.S_ISLNK(mode):
            target = os.readlink(path)
            if Path(target).is_absolute() or not path.resolve(strict=True).is_relative_to(root):
                raise ValueError(f'External payload link: {path}')
            result[name] = {'kind': 'symlink', 'target': target}
        elif stat.S_ISREG(mode):
            if mode & 0o7022:
                raise ValueError(f'Unsafe payload permissions: {path}')
            result[name] = {'kind': 'file', 'sha256': checksum(path), 'mode': stat.S_IMODE(mode)}
        elif stat.S_ISDIR(mode):
            shared_permissions(path, mode, directory=True)
        else:
            raise ValueError(f'Special payload file: {path}')
    return result


def directories(path, create=False):
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError(f'Expected a plain absolute installation path: {path}')
    for parent in [*reversed(path.parents), path]:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise ValueError(f'Invalid installation directory: {parent}')
        if create and not parent.exists():
            parent.mkdir(mode=0o755)
            parent.chmod(0o755)


@contextmanager
def locked(parent):
    descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def module_text(component):
    root = PREFIXES[component]
    if component == 'cudss':
        return (f'setenv CUDSS_DIR {{{root}}}\n'
                f'setenv CUDSS_LIBRARY {{{root}/lib/libcudss.so.1}}\n'
                f'setenv CUDSS_THREADING_LIB {{{root}/lib/libcudss_mtlayer_gomp.so.1}}\n'
                f'setenv CUDSS_THREADING_LAYER {{{root}/lib/libcudss_mtlayer_gomp.so.1}}\n'
                f'prepend-path CPATH {{{root}/include}}\n'
                f'prepend-path LIBRARY_PATH {{{root}/lib}}\n'
                f'prepend-path LD_LIBRARY_PATH {{{root}/lib}}\n')
    if component == 'pypardiso':
        return (f'setenv PYPARDISO_MKL_RT {{{MKL_PREFIX}/lib/libmkl_rt.so.2}}\n'
                f'prepend-path PYTHONPATH {{{root}}}\n')
    return ('#%Module1.0\n'
            'module-whatis {MUMPS 5.9.2; Features: CPU MPI/OpenMP sparse direct solver; '
            's/d/c/z shared libraries, PORD, MKL LP64}\n'
            'proc ModulesHelp { } {\n'
            f'    puts stderr {{Static build and dependency record: {root}/share/sai/BUILD-INFO.txt}}\n'
            '}\nconflict MUMPS\n'
            + ''.join(f'depends-on {{{module}}}\n' for module in DEPENDENCIES)
            + f'setenv MUMPS_DIR {{{root}}}\nsetenv MUMPS_ROOT {{{root}}}\n'
            + f'prepend-path CPATH {{{root}/include}}\n'
            + f'prepend-path LIBRARY_PATH {{{root}/lib}}\n'
            + f'prepend-path LD_LIBRARY_PATH {{{root}/lib}}\n')


def module_update(component, original):
    fragment = module_text(component)
    if component == 'mumps':
        if original is not None and original != fragment:
            raise ValueError('A different MUMPS module already exists; preserved.')
        return fragment
    if original is None or not original.startswith('#%Module'):
        raise ValueError(f'Expected the existing Tcl module for {component}.')
    begin, end = f'# BEGIN SAI SOLVER {component}', f'# END SAI SOLVER {component}'
    block = begin + '\n' + fragment + end + '\n'
    lines = original.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip('\r\n') == begin]
    ends = [i for i, line in enumerate(lines) if line.rstrip('\r\n') == end]
    if (original.count(begin) != len(starts) or original.count(end) != len(ends)
            or len(starts) != len(ends) or len(starts) > 1 or (starts and starts[0] >= ends[0])):
        raise ValueError(f'Malformed managed module block: {component}')
    if starts:
        return ''.join(lines[:starts[0]]) + block + ''.join(lines[ends[0] + 1:])
    return original + ('\n' if original.endswith('\n') else '\n\n') + block


def module_file(component):
    path = MODULES[component]
    if component == 'mumps':
        directories(path.parent)
        if path.is_symlink():
            raise ValueError('Refusing a symbolic-link MUMPS module.')
    else:
        path = path.resolve(strict=True)  # Retain existing site module symlinks.
    if not path.exists():
        return path, None
    mode = path.stat().st_mode
    if not stat.S_ISREG(mode):
        raise ValueError(f'Expected a regular modulefile: {path}')
    shared_permissions(path, mode)
    return path, path.read_bytes().decode('utf-8')


def preflight(package, installed=False):
    release = json.loads((package / 'release.json').read_text())
    sources = json.loads((PACKAGE / 'sources.json').read_text())['packages']
    if (release.get('schema') != 1 or release.get('sources') != sources
            or release.get('prefixes') != {key: str(value) for key, value in PREFIXES.items()}
            or set(release.get('files', {})) != set(PREFIXES)):
        raise ValueError('Release sources, schema or installation prefixes do not match.')
    dependencies = [CUDA_PREFIX / 'lib64' / name for name in
                    ('libcudart.so.12', 'libcublas.so.12', 'libnvrtc.so.12')]
    dependencies.append(MKL_PREFIX / 'lib/libmkl_rt.so.2')
    if any(not path.is_file() for path in dependencies) or not any(
            path.is_file() for path in (CUDA_PREFIX / 'lib64').glob('libnvrtc-builtins.so*')):
        raise ValueError('Required CUDA 12 or oneMKL runtime files are missing.')
    for component, destination in PREFIXES.items():
        directories(destination)
        expected = release['files'][component]
        if component == 'mumps' and expected.get('share/sai/BUILD-INFO.txt', {}).get('kind') != 'file':
            raise ValueError('Missing MUMPS static build record in release manifest.')
        if not expected or inventory(destination if installed else package / component) != expected:
            raise ValueError(f'File, link or mode mismatch: {component}')
        if not installed and destination.exists() and inventory(destination) != expected:
            raise ValueError(f'A different installation exists: {destination}')
        path, original = module_file(component)
        updated = module_update(component, original)
        if installed and original != updated:
            raise ValueError(f'Module configuration differs: {path}')
    return release


def publish(source, destination, expected):
    directories(destination.parent, create=True)
    with locked(destination.parent):
        directories(destination)
        if destination.exists():
            if inventory(destination) != expected:
                raise ValueError(f'Existing installation is different: {destination}')
            return
        stage = Path(tempfile.mkdtemp(prefix='.solver-stage-', dir=destination.parent))
        try:
            shutil.copytree(source, stage, symlinks=True, dirs_exist_ok=True)
            for path in [stage, *stage.rglob('*')]:
                if path.is_dir() and not path.is_symlink():
                    path.chmod(0o755)
            if inventory(stage) != expected:
                raise ValueError('Prepared payload changed while copying.')
            if os.path.lexists(destination):
                raise ValueError('Installation destination appeared while copying; preserved.')
            stage.rename(destination)
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def configure_module(component):
    path, _ = module_file(component)
    directories(path.parent, create=True)
    with locked(path.parent):
        path, original = module_file(component)
        updated = module_update(component, original)
        if original == updated:
            return
        if original is not None:
            backup = path.with_name(path.name + '.before-sparse-solvers-' + checksum(path)[:16])
            if os.path.lexists(backup):
                if backup.is_symlink() or backup.read_bytes() != path.read_bytes():
                    raise ValueError(f'Conflicting module backup: {backup}')
            else:
                with backup.open('xb') as stream:
                    stream.write(path.read_bytes())
                shutil.copystat(path, backup)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.solver-module-', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(updated)
            if original is None:
                temporary.chmod(0o644)
                os.link(temporary, path)  # Never replace an existing new module.
            else:
                shutil.copystat(path, temporary)
                os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for mode in ('check', 'install', 'verify'):
        modes.add_argument('--' + mode, dest='mode', action='store_const', const=mode)
    parser.set_defaults(mode='check')
    parser.add_argument('--package', type=Path, default=PACKAGE / 'prepared')
    args = parser.parse_args()
    try:
        release = preflight(args.package.resolve(), installed=args.mode == 'verify')
        if args.mode == 'install':
            for component, destination in PREFIXES.items():
                publish(args.package / component, destination, release['files'][component])
                configure_module(component)
            preflight(args.package.resolve(), installed=True)
        print(f'{args.mode}: solver files and module configuration OK')
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
