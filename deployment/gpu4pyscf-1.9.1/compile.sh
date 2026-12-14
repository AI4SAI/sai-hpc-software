#!/bin/bash
set -euxo pipefail
export CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3
export PATH="$CUDA_HOME/bin:/usr/bin:/bin" LD_LIBRARY_PATH="$CUDA_HOME/lib64"
export TMPDIR=/workspace/tmp
test ! -w /opt/devtools
test ! -w /input
test ! -w /control
cd /input
sha256sum -c /control/source.sha256
cd /workspace
mkdir source
tar xzf /input/source.tar.gz --strip-components=1 -C source
grep -Fx "__version__ = '1.9.1'" source/gpu4pyscf/__init__.py
nvcc --version
cmake --version
gcc --version
flags="-march=x86-64 -mtune=generic"
cmake -S source/gpu4pyscf/lib -B build -DCMAKE_BUILD_TYPE=Release \
    '-DCUDA_ARCHITECTURES=70-real;80-real' -DBUILD_MARCH_NATIVE=OFF \
    "-DCMAKE_C_FLAGS=$flags" "-DCMAKE_CXX_FLAGS=$flags" "-DCMAKE_Fortran_FLAGS=$flags" \
    -DCMAKE_CUDA_FLAGS=-Xcompiler=-march=x86-64,-mtune=generic \
    -DBUILD_LIBXC=OFF -DBUILD_CUTLASS=OFF -DBUILD_SOLVENT=ON \
    -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
jobs=$(/usr/bin/python3 -c 'import os; print(min(4, len(os.sched_getaffinity(0))))')
cmake --build build --parallel "$jobs" --verbose >compile.log 2>&1
sha256sum source/gpu4pyscf/lib/*.so >built.sha256
cat built.sha256
