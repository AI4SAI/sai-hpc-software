"""Reject an incompatible cached CUDA build before incremental compilation."""
from pathlib import Path
import sys


def validate(path, prefix):
    cache = {}
    for line in Path(path).read_text().splitlines():
        if line and not line.startswith(('#', '//')) and ':' in line and '=' in line:
            key, value = line.split('=', 1)
            cache[key.split(':', 1)[0]] = value
    expected = {
        'CMAKE_HOME_DIRECTORY': '/workspace/source',
        'CMAKE_INSTALL_PREFIX': prefix,
        'CMAKE_BUILD_TYPE': 'Release',
        'CMAKE_C_COMPILER': '/opt/devtools/gcc/13.3.0/bin/gcc',
        'CMAKE_Fortran_COMPILER': '/opt/devtools/gcc/13.3.0/bin/gfortran',
        'CMAKE_CUDA_HOST_COMPILER': '/opt/devtools/gcc/13.3.0/bin/g++',
        'CMAKE_CUDA_ARCHITECTURES': '70-real;80-real',
        'CMAKE_C_FLAGS': '-O3 -march=native -mtune=native -ffp-contract=off',
        'CMAKE_CUDA_FLAGS': '-O3 -Xcompiler=-march=native,-mtune=native,-ffp-contract=off --fmad=false',
        'ENABLE_CUDA': 'ON', 'ENABLE_FORTRAN': 'ON', 'BUILD_TESTING': 'ON',
        'BUILD_SHARED_LIBS': 'ON', 'MAXORDER': '4', 'XC_TEST_FLAGS': 'XC_FLAGS_ON_HOST',
    }
    for key, value in expected.items():
        if cache.get(key) != value:
            raise ValueError('incompatible cached build: ' + key)


if __name__ == '__main__':
    validate(sys.argv[1], sys.argv[2])
