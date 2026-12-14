#!/usr/bin/env python3
"""Record the build and assemble only the runtime payload inside the overlay."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def capture(argv):
    return subprocess.check_output(argv, text=True, stderr=subprocess.STDOUT).strip()


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def dependencies(output):
    lock = json.loads(Path('/recipe/lock.json').read_text())
    probe = ('import json,sys,sysconfig,numpy,setuptools,wheel; '
             'print(json.dumps(dict(executable=sys.executable,version=sys.version.split()[0],'
             'soabi=sysconfig.get_config_var("SOABI"),include=sysconfig.get_path("include"),'
             'numpy=numpy.__version__,numpy_path=numpy.__file__,setuptools=setuptools.__version__,'
             'wheel=wheel.__version__)))')
    python = json.loads(capture([lock['python'], '-c', probe]))
    if python['version'] != lock['python_version'] or python['numpy'] != lock['numpy_version']:
        raise ValueError('site Python or NumPy changed; requalify the locked dependency set')
    if python['soabi'] != 'cpython-312-x86_64-linux-gnu':
        raise ValueError('unexpected Python ABI')
    record = dict(python=python, hostname=os.environ['SAI_BUILD_NODE'],
                  job=os.environ['SAI_BUILD_JOB'], partition=os.environ['SAI_BUILD_PARTITION'],
                  lscpu=capture(['/usr/bin/lscpu']),
                  gcc=capture(['/usr/bin/gcc', '--version']),
                  gcc_native=capture(['/usr/bin/gcc', '-march=native', '-mtune=native', '-Q', '--help=target']),
                  cmake=capture(['/usr/bin/cmake', '--version']),
                  swig=capture(['/usr/bin/swig', '-version']),
                  doxygen=capture(['/usr/bin/doxygen', '--version']),
                  cuda=capture([lock['cuda'] + '/bin/nvcc', '--version']),
                  gpu=capture(['nvidia-smi', '--query-gpu=name,driver_version,uuid,compute_cap', '--format=csv']),
                  cflags=os.environ['CFLAGS'], cxxflags=os.environ['CXXFLAGS'],
                  compiler='/usr/bin/gcc', cxx_compiler='/usr/bin/g++', cuda_root=lock['cuda'],
                  cxx_runtime=str(Path('/usr/lib/x86_64-linux-gnu/libstdc++.so.6').resolve()),
                  cxx_runtime_sha256=digest('/usr/lib/x86_64-linux-gnu/libstdc++.so.6'),
                  build_jobs=os.environ['BUILD_JOBS'],
                  mounts=Path('/proc/self/mountinfo').read_text())
    write(output, record)


def build_dependencies():
    lock = json.loads(Path('/recipe/lock.json').read_text())
    wheel = Path('/input/fixed') / lock['cython_file']
    if digest(wheel) != lock['cython_sha256']:
        raise ValueError('Cython source wheel checksum changed')
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall('/workspace/build-dependencies')


def install_wheel(prefix):
    wheels = list(Path('/workspace/build/python/dist').glob('*8.6.1-*.whl'))
    if len(wheels) != 1:
        raise ValueError('expected one source-built OpenMM 8.6.1 wheel')
    with zipfile.ZipFile(wheels[0]) as archive:
        archive.extractall(prefix / 'python')
    (prefix / 'bin').mkdir(exist_ok=True)


def finalize(prefix):
    request = json.loads(Path('/input/job/request.json').read_text())
    identity = request['identity']
    share = prefix / 'share/sai'
    share.mkdir(parents=True, exist_ok=True)
    write(share / 'release-identity.json', identity)
    deps = json.loads(Path('/results/dependencies.json').read_text())
    deps.pop('mounts')
    write(share / 'build-provenance.json', dict(identity=identity, dependencies=deps,
          recipe_files=request['recipe_files'], lock=json.loads(Path('/recipe/lock.json').read_text()),
          python_packaging='Upstream setup.py bdist_wheel, generated IS_RELEASED=True; no scientific source edits',
          cuda_compilation='NVRTC 12.4 JIT for the allocated V100 compute_70 device'))
    # C/C++ headers and CMake development files are not needed to run this package.
    for name in ('include', 'examples', 'lib/cmake'):
        path = prefix / name
        if path.exists():
            shutil.rmtree(path)
    for path in (prefix / 'python').rglob('*'):
        if path.is_file() and path.suffix in ('.pyx', '.pxd', '.cpp', '.h', '.pyc'):
            path.unlink()
    source = Path('/workspace/source')
    for path in source.rglob('*'):
        if path.is_file() and path.name.lower().startswith(('license', 'copying', 'copyright')):
            dest = prefix / 'share/licenses/openmm' / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
    entry = dict(identity=identity,
                 commands={name: 'bin/' + name for name in ('openmm-python', 'python', 'python3')},
                 external_roots=['/opt/devtools/nvidia/cuda-12.4.1', '/opt/devtools/anaconda3',
                                 '/opt/modules/modulefiles/devtools'],
                 runtime=dict(modules=['cuda/12.4.1'],
                              prepend=dict(MODULEPATH=['/opt/modules/modulefiles/devtools'],
                                           PATH=[str(prefix / 'bin')]),
                              set=dict(OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1')))
    write('/workspace/native-entry.json', entry)
    for path in [prefix, *prefix.rglob('*')]:
        if path.is_symlink():
            continue
        path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)


if __name__ == '__main__':
    action = sys.argv[1]
    if action == 'dependencies':
        dependencies(sys.argv[2])
    elif action == 'build-dependencies':
        build_dependencies()
    elif action == 'install-wheel':
        install_wheel(Path(sys.argv[2]))
    elif action == 'finalize':
        finalize(Path(sys.argv[2]))
    else:
        raise ValueError(action)
