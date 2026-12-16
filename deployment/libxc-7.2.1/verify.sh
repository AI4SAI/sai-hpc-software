#!/usr/bin/env bash
set -eo pipefail
prefix=${1:?installed partition prefix}
out=${2:?result directory}
scratch=${3:?private build directory}
python=${4:?test interpreter}
cpu_reference=${5:-}
recipe=$(cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$out" "$scratch"
export PATH=/opt/devtools/gcc/13.3.0/bin:/opt/devtools/nvidia/cuda-12.4.1/bin:/usr/bin:/bin
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
export CUDA_PATH=/opt/devtools/nvidia/cuda-12.4.1 CUPY_CACHE_DIR="$scratch/cupy-cache" TMPDIR="$scratch"
nvbin=/opt/devtools/nvidia/hpc_sdk/Linux_x86_64/26.3/compilers/bin
mkdir -p "$scratch/nvhpc-config"
"$nvbin/makelocalrc" -x -d "$scratch/nvhpc-config" -no-cuda \
  -gcc /opt/devtools/gcc/13.3.0/bin/gcc -gpp /opt/devtools/gcc/13.3.0/bin/g++ \
  -g77 /opt/devtools/gcc/13.3.0/bin/gfortran > "$out/nvhpc-config.log" 2>&1
export NVLOCALRC="$scratch/nvhpc-config/localrc"
for backend in cpu cuda; do
  installed=$prefix/$backend-gnu13
  if [[ "$backend" == cpu && ! -d "$installed" && -n "$cpu_reference" ]]; then
    installed=$cpu_reference
    printf '%s\n' "$installed" > "$out/external-cpu-reference.txt"
  fi
  [[ -d "$installed" ]] || { [[ "$backend" == cuda && "${prefix##*/}" == DSPRHBM ]] && continue; exit 1; }
  export PYTHONPATH="$installed/share/sai"
  export LD_LIBRARY_PATH="$installed/lib:/opt/devtools/gcc/13.3.0/lib64:/opt/devtools/nvidia/cuda-12.4.1/lib64:/.singularity.d/libs"
  cuda_consumer=OFF
  if [[ "$backend" == cuda ]]; then cuda_consumer=ON; fi
  cmake -S "$recipe" -B "$scratch/$backend" -DLibxc_DIR="$installed/lib/cmake/Libxc" \
    -DSAI_TEST_CUDA="$cuda_consumer" \
    -DCMAKE_C_COMPILER=/opt/devtools/gcc/13.3.0/bin/gcc -DCMAKE_CXX_COMPILER=/opt/devtools/gcc/13.3.0/bin/g++ \
    -DCMAKE_Fortran_COMPILER=/opt/devtools/gcc/13.3.0/bin/gfortran > "$out/$backend-cmake.log" 2>&1
  cmake --build "$scratch/$backend" --parallel 2 >> "$out/$backend-cmake.log" 2>&1
  ctest --test-dir "$scratch/$backend" --output-on-failure >> "$out/$backend-cmake.log" 2>&1
  mode=cpu
  options=()
  if [[ "$backend" == cuda ]]; then mode=host; options=(--reference "$out/cpu-grid.npz"); fi
  "$python" "$recipe/check_grid.py" "$mode" "$out/$backend-grid.npz" --suite common "${options[@]}" > "$out/$backend-grid.log" 2>&1
  nvf=/opt/devtools/nvidia/hpc_sdk/Linux_x86_64/26.3/compilers/bin/nvfortran
  wrapper=$installed/fortran/nvhpc26.3
  "$nvf" "$recipe/consumer.f90" -I"$wrapper/include" -L"$wrapper/lib" -L"$installed/lib" -lxcf03 -lxc -o "$scratch/$backend-nvfortran"
  LD_LIBRARY_PATH="$wrapper/lib:$LD_LIBRARY_PATH" "$scratch/$backend-nvfortran" > "$out/$backend-nvfortran.log"
  if [[ "$backend" == cuda ]]; then
    cuobjdump --list-elf "$installed/lib/libxc.so" > "$out/cuda-images.txt"
    grep -q sm_70 "$out/cuda-images.txt"
    grep -q sm_80 "$out/cuda-images.txt"
    gfortran "$recipe/consumer_gpu.f90" -I"$installed/include" -L"$installed/lib" -lxcf03 -lxc \
      -L/opt/devtools/nvidia/cuda-12.4.1/lib64 -lcudart -o "$scratch/gfortran-gpu"
    "$scratch/gfortran-gpu" > "$out/gfortran-gpu.log"
    "$nvf" "$recipe/consumer_gpu.f90" -I"$wrapper/include" -L"$wrapper/lib" -L"$installed/lib" -lxcf03 -lxc \
      -L/opt/devtools/nvidia/cuda-12.4.1/lib64 -lcudart -o "$scratch/nvfortran-gpu"
    LD_LIBRARY_PATH="$wrapper/lib:$LD_LIBRARY_PATH" "$scratch/nvfortran-gpu" > "$out/nvfortran-gpu.log"
    # Preserve interface evidence even when the strict scientific comparison fails.
    "$python" "$recipe/check_grid.py" device "$out/device-grid.npz" --suite common --reference "$out/cpu-grid.npz" > "$out/device-grid.log" 2>&1
  fi
  ldd "$installed/lib/libxc.so" > "$out/$backend-ldd.txt"
  if grep -q 'not found' "$out/$backend-ldd.txt"; then exit 1; fi
done
printf '%s\n' PASS > "$out/PASS"
