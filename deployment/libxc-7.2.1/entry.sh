#!/usr/bin/env bash
# All source, build and installation writes stay in the managed overlay.
set -eo pipefail
umask 022
export PATH=/opt/devtools/gcc/13.3.0/bin:/opt/devtools/nvidia/cuda-12.4.1/bin:/usr/bin:/bin
export LD_LIBRARY_PATH=/opt/devtools/gcc/13.3.0/lib64:/opt/devtools/nvidia/cuda-12.4.1/lib64:/.singularity.d/libs
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export TMPDIR=/workspace/tmp CUPY_CACHE_DIR=/workspace/cupy-cache CUDA_PATH=/opt/devtools/nvidia/cuda-12.4.1
unset PYTHONHOME PYTHONPATH
mkdir -p /workspace/tmp
partition=$(python3 -c 'import json;print(json.load(open("/input/job/request.json"))["partition"])')
prefix=/opt/devtools/libxc/7.2.1/$partition
test ! -w /recipe
test ! -w /control
test ! -w /input/fixed
test ! -w /opt/devtools/gcc/13.3.0
case "${1:?phase}" in
build|resume-build)
  printf '%s  %s\n' fc85672f1bc617152075732e64590fc5120526d726a4aa9b6b8489a341783455 /input/fixed/libxc-7.2.1.tar.bz2 | sha256sum -c -
  if [[ "$1" == build ]]; then
    test ! -e "$prefix"
    mkdir /workspace/source
    tar -xf /input/fixed/libxc-7.2.1.tar.bz2 -C /workspace/source --strip-components=1
  else
    python3 /recipe/resume_cache.py /workspace/build-cuda/CMakeCache.txt "$prefix/cuda-gnu13"
    test -f "$prefix/cpu-gnu13/lib/libxc.so"
    test -f "$prefix/cpu-gnu13/fortran/nvhpc26.3/lib/libxcf03.so"
    find /workspace/build-cuda -name '*.o' -printf '%P\n' > /results/reused-objects.txt
    test -s /results/reused-objects.txt
  fi
  src=/workspace/source
  lscpu -J > /results/cpu.json
  gcc -march=native -mtune=native -Q --help=target > /results/gcc-native.txt
  gcc --version > /results/gcc-version.txt
  gfortran --version > /results/gfortran-version.txt
  /test-env/bin/python -m pip freeze > /results/test-environment.txt
  backends=(cpu)
  if [[ "$partition" != DSPRHBM ]]; then
    backends+=(cuda)
    nvidia-smi > /results/nvidia-smi.txt
    nvcc --version > /results/nvcc-version.txt
  fi
  for backend in "${backends[@]}"; do
    # The matching CPU installation already passed upstream CTest. Keep it intact.
    if [[ "$1" == resume-build && "$backend" == cpu ]]; then continue; fi
    build=/workspace/build-$backend
    installed=$prefix/$backend-gnu13
    options=(-DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$installed"
      -DCMAKE_INSTALL_LIBDIR=lib -DBUILD_SHARED_LIBS=ON -DENABLE_FORTRAN=ON
      -DBUILD_TESTING=ON -DBUILD_EXAMPLES=ON -DMAXORDER=4
      -DCMAKE_C_COMPILER=/opt/devtools/gcc/13.3.0/bin/gcc
      -DCMAKE_Fortran_COMPILER=/opt/devtools/gcc/13.3.0/bin/gfortran
      '-DCMAKE_C_FLAGS=-O3 -march=native -mtune=native -ffp-contract=off'
      '-DCMAKE_Fortran_FLAGS=-O3 -march=native -mtune=native -ffp-contract=off'
      '-DCMAKE_INSTALL_RPATH=$ORIGIN;/opt/devtools/gcc/13.3.0/lib64'
      -DPYTHON_EXECUTABLE=/test-env/bin/python3 -DXC_TEST_FLAGS=XC_FLAGS_ON_HOST)
    if [[ "$backend" = cuda ]]; then
      options+=(-DENABLE_CUDA=ON '-DCMAKE_CUDA_ARCHITECTURES=70-real;80-real'
        '-DCMAKE_CUDA_FLAGS=-O3 -Xcompiler=-march=native,-mtune=native,-ffp-contract=off --fmad=false'
        -DCMAKE_CUDA_HOST_COMPILER=/opt/devtools/gcc/13.3.0/bin/g++)
    else
      options+=(-DENABLE_CUDA=OFF)
    fi
    if [[ "$1" == build ]]; then
      cmake -S "$src" -B "$build" "${options[@]}" > /results/$backend-configure.log 2>&1
    fi
    cmake --build "$build" --parallel "$BUILD_JOBS" > /results/$backend-build.log 2>&1
    cmake --install "$build" > /results/$backend-install.log 2>&1
    ctest --test-dir "$build" --output-on-failure --parallel 2 --output-junit /results/$backend-ctest.xml > /results/$backend-ctest.log 2>&1
    cp "$build/CMakeCache.txt" /results/$backend-CMakeCache.txt
    mkdir -p "$installed/share/sai" "$installed/share/doc/libxc"
    cp -a "$src/pylibxc" "$installed/share/sai/"
    cp "$src/"{COPYING,AUTHORS,CITATION.cff,ChangeLog.md} "$installed/share/doc/libxc/"
    cp /input/job/request.json "$installed/share/sai/build-request.json"
    wrapper=$installed/fortran/nvhpc26.3
    mkdir -p "$wrapper/include" "$wrapper/lib" "$build/nvhpc"
    pushd "$build/nvhpc"
    nvf=/opt/devtools/nvidia/hpc_sdk/Linux_x86_64/26.3/compilers/bin/nvfortran
    "$nvf" -fpic -Mpreprocess -I"$src/src" -module "$wrapper/include" -c "$src/src/libxc_master.F90" -o wrapper.o
    "$nvf" -shared wrapper.o -L"$installed/lib" -lxc '-Wl,-rpath,$ORIGIN/../../../lib' -o "$wrapper/lib/libxcf03.so"
    popd
  done
  bash /recipe/verify.sh "$prefix" /results/build-accept /workspace/consumers /test-env/bin/python3
  python3 /recipe/inventory.py "$prefix" /results/payload.json
  python3 /control/cp2k_overlay_sync.py build
  ;;
verify-installed)
  # Recovery uses a private copy of a terminated build with successful upstream CTest.
  # No compiler, install or source modification is performed in this phase.
  bash /recipe/verify.sh "$prefix" /results/build-accept /workspace/recovery-consumers /test-env/bin/python3
  python3 /recipe/inventory.py "$prefix" /results/payload.json
  python3 /control/cp2k_overlay_sync.py build
  ;;
pack)
  bash /control/create_rootfs.sh /workspace/export
  mkdir -p "/workspace/export$(dirname "$prefix")"
  cp -a "$prefix" "/workspace/export$prefix"
  chmod -R a+rX,u+w,go-w "/workspace/export$prefix"
  mksquashfs /workspace/export /workspace/final.squashfs -noappend -all-root -no-xattrs -processors "$BUILD_JOBS" > /results/squashfs.log
  python3 /control/cp2k_overlay_sync.py export
  ;;
*) exit 2;;
esac
