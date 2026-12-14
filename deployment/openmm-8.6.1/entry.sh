#!/usr/bin/env bash
# Runs only inside the repository's managed file-backed overlay.
set -euo pipefail
umask 022
export PATH=/usr/bin:/bin
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
unset PYTHONHOME PYTHONPATH
export CUDA_HOME=/opt/devtools/nvidia/cuda-12.4.1
export LD_LIBRARY_PATH="$CUDA_HOME/lib64:/.singularity.d/libs"
export CC=/usr/bin/gcc CXX=/usr/bin/g++ LDSHARED='/usr/bin/gcc -shared'
export CFLAGS='-O3 -DNDEBUG -march=native -mtune=native'
export CXXFLAGS="$CFLAGS"
export OPENMM_CPU_THREADS=2 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export TMPDIR=/workspace/tmp
prefix=$(/usr/bin/python3 -c 'import json; print(json.load(open("/input/job/request.json"))["identity"]["install_prefix"])')
python=/opt/devtools/anaconda3/bin/python
mkdir -p /workspace/tmp
test ! -w /control
test ! -w /recipe
test ! -w /input/fixed
test ! -w /input/job
test ! -w /usr
test ! -w /opt/devtools
case "${1:?phase required}" in
build|charge)
  if [[ "$1" = build ]]; then
    /usr/bin/python3 /recipe/metadata.py dependencies /results/dependencies.json
    /usr/bin/python3 /recipe/probe_cuda.py "$CUDA_HOME" /results/cuda-preflight.json
    git init /workspace/source
    git -C /workspace/source -c core.hooksPath=/dev/null fetch --depth=1 --no-tags /input/fixed/repository b399af4725573963b46d6c1083fdcf7a37615857
    git -C /workspace/source -c core.hooksPath=/dev/null checkout --detach FETCH_HEAD
    test "$(git -C /workspace/source rev-parse HEAD)" = b399af4725573963b46d6c1083fdcf7a37615857
    /usr/bin/python3 /recipe/metadata.py build-dependencies
    export PYTHONPATH=/workspace/build-dependencies
    options=(
      -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$prefix"
      -DCMAKE_C_COMPILER=/usr/bin/gcc -DCMAKE_CXX_COMPILER=/usr/bin/g++
      "-DCMAKE_C_FLAGS_RELEASE=$CFLAGS" "-DCMAKE_CXX_FLAGS_RELEASE=$CXXFLAGS"
      -DPYTHON_EXECUTABLE="$python" -DSWIG_EXECUTABLE=/usr/bin/swig -DDOXYGEN_EXECUTABLE=/usr/bin/doxygen
      -DCUDAToolkit_ROOT="$CUDA_HOME" -DOPENMM_BUILD_CUDA_LIB=ON
      -DOPENMM_BUILD_CPU_LIB=ON -DOPENMM_BUILD_OPENCL_LIB=OFF -DOPENMM_BUILD_HIP_LIB=OFF
      -DOPENMM_BUILD_PYTHON_WRAPPERS=ON -DOPENMM_BUILD_SHARED_LIB=ON -DOPENMM_BUILD_STATIC_LIB=OFF
      -DOPENMM_BUILD_EXAMPLES=OFF -DBUILD_TESTING=ON
      -DCMAKE_INSTALL_RPATH_USE_LINK_PATH=ON
      "-DCMAKE_INSTALL_RPATH=$prefix/lib;$CUDA_HOME/lib64"
      -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
    )
    printf '%q ' /usr/bin/cmake -S /workspace/source -B /workspace/build "${options[@]}" > /results/configure-command.txt
    /usr/bin/cmake -S /workspace/source -B /workspace/build "${options[@]}"
    /usr/bin/cmake --build /workspace/build --parallel "$BUILD_JOBS"
    /usr/bin/cmake --install /workspace/build
    # Build the upstream Python wheel against the exact installed core libraries.
    # Wheel packaging avoids PythonInstall writing to the shared site interpreter.
    export OPENMM_LIB_PATH="$prefix/lib" OPENMM_INCLUDE_PATH="$prefix/include"
    cd /workspace/build/python
    sed -i 's/^IS_RELEASED = False$/IS_RELEASED = True/' setup.py
    "$python" setup.py bdist_wheel > /results/python-build.log 2>&1
    /usr/bin/python3 /recipe/metadata.py install-wheel "$prefix"
    install -m 0755 /recipe/openmm-python "$prefix/bin/openmm-python"
    ln -s openmm-python "$prefix/bin/python"
    ln -s openmm-python "$prefix/bin/python3"
    cp /workspace/build/CMakeCache.txt /results/
    cp /workspace/build/compile_commands.json /results/
    cp /workspace/build/python/setup.py /results/python-setup.py
    cd /workspace
    export OPENMM_PLUGIN_DIR="$prefix/lib/plugins" LD_LIBRARY_PATH="$prefix/lib:$prefix/lib/plugins:$LD_LIBRARY_PATH"
    unset PYTHONPATH
    set +e
    /usr/bin/ctest --test-dir /workspace/build --output-on-failure --timeout 300 -j 2 --output-junit /results/ctest.xml > /results/ctest.log 2>&1
    test_rc=$?
    set -e
    printf '%s\n' "$test_rc" > /results/ctest.exit
  else
    cd /workspace
    export OPENMM_PLUGIN_DIR="$prefix/lib/plugins" LD_LIBRARY_PATH="$prefix/lib:$prefix/lib/plugins:$LD_LIBRARY_PATH"
    cp /results/ctest-qualification.json /results/ctest-before-charge.json
    /usr/bin/python3 /recipe/qualify-charge.py
  fi
  /usr/bin/python3 /recipe/qualify-tests.py
  "$prefix/bin/openmm-python" -m openmm.testInstallation > /results/build-installation.log 2>&1
  "$prefix/bin/openmm-python" /recipe/accept.py --prefix "$prefix" \
    --installation-log /results/build-installation.log --output /results/build-science.json
  /usr/bin/python3 /recipe/metadata.py finalize "$prefix"
  /usr/bin/python3 /control/export_native.py inventory --entry /workspace/native-entry.json
  /usr/bin/python3 /control/cp2k_overlay_sync.py build
  ;;
pack)
  /usr/bin/bash /control/create_rootfs.sh /workspace/export
  mkdir -p "/workspace/export$(dirname "$prefix")"
  cp -a "$prefix" "/workspace/export$prefix"
  env -u LD_PRELOAD /usr/bin/python3 /recipe/pack-permissions.py
  env -u LD_PRELOAD mksquashfs /workspace/export /workspace/final.squashfs -noappend -all-root -no-xattrs -processors "$BUILD_JOBS" > /results/squashfs.log
  /usr/bin/python3 /control/cp2k_overlay_sync.py export
  ;;
*) exit 2 ;;
esac
