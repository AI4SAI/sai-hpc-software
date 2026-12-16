#!/usr/bin/env bash
# Run with bash inside an explicit one-GPU Slurm allocation; no public writes.
set -eo pipefail
task_root=${1:?existing native reference task root}
recipe=$(cd -- "$(dirname -- "$0")" && pwd)
partition=${SLURM_JOB_PARTITION:?}
result=$task_root/results/$partition/interfaces-${SLURM_JOB_ID:?}
mkdir -p "$result/nvhpc-config"
export PATH=/opt/devtools/gcc/13.3.0/bin:/opt/devtools/nvidia/cuda-12.4.1/bin:/usr/bin:/bin
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
export CUDA_PATH=/opt/devtools/nvidia/cuda-12.4.1
nvbin=/opt/devtools/nvidia/hpc_sdk/Linux_x86_64/26.3/compilers/bin
"$nvbin/makelocalrc" -x -d "$result/nvhpc-config" -no-cuda \
  -gcc /opt/devtools/gcc/13.3.0/bin/gcc -gpp /opt/devtools/gcc/13.3.0/bin/g++ \
  -g77 /opt/devtools/gcc/13.3.0/bin/gfortran > "$result/nvhpc-config.log" 2>&1
export NVLOCALRC="$result/nvhpc-config/localrc"
lscpu -J > "$result/cpu.json"
nvidia-smi > "$result/nvidia-smi.txt"
for backend in cpu cuda; do
  installed=$task_root/stage/opt/devtools/libxc/7.2.1/$partition/$backend-gnu13
  export LD_LIBRARY_PATH="$installed/lib:/opt/devtools/gcc/13.3.0/lib64:/opt/devtools/nvidia/cuda-12.4.1/lib64"
  cuda_consumer=OFF
  if [[ "$backend" == cuda ]]; then cuda_consumer=ON; fi
  cmake -S "$recipe" -B "$result/$backend" -DLibxc_DIR="$installed/lib/cmake/Libxc" \
    -DSAI_TEST_CUDA="$cuda_consumer" -DCMAKE_C_COMPILER=gcc -DCMAKE_CXX_COMPILER=g++ \
    -DCMAKE_Fortran_COMPILER=gfortran > "$result/$backend-cmake.log" 2>&1
  cmake --build "$result/$backend" --parallel 2 >> "$result/$backend-cmake.log" 2>&1
  ctest --test-dir "$result/$backend" --output-on-failure >> "$result/$backend-cmake.log" 2>&1
  wrapper=$result/$backend-nvhpc
  mkdir "$wrapper"
  cd "$wrapper"
  "$nvbin/nvfortran" -fpic -Mpreprocess -I"$task_root/source/libxc-7.2.1/src" \
    -module "$wrapper" -c "$task_root/source/libxc-7.2.1/src/libxc_master.F90" -o wrapper.o
  "$nvbin/nvfortran" -shared wrapper.o -L"$installed/lib" -lxc -o libxcf03.so
  "$nvbin/nvfortran" "$recipe/consumer.f90" -I"$wrapper" -L"$wrapper" -L"$installed/lib" \
    -lxcf03 -lxc -o nvfortran-host
  LD_LIBRARY_PATH="$wrapper:$LD_LIBRARY_PATH" ./nvfortran-host > "$result/$backend-nvfortran.log"
  if [[ "$backend" == cuda ]]; then
    cuobjdump --list-elf "$installed/lib/libxc.so" > "$result/cuda-images.txt"
    grep -q sm_70 "$result/cuda-images.txt"
    grep -q sm_80 "$result/cuda-images.txt"
    mkdir "$result/gnu-device"
    cd "$result/gnu-device"
    gfortran "$recipe/consumer_gpu.f90" -I"$installed/include" -L"$installed/lib" -lxcf03 -lxc \
      -L"$CUDA_PATH/lib64" -lcudart -o gfortran-device
    ./gfortran-device > "$result/gfortran-device.log"
    "$nvbin/nvfortran" "$recipe/consumer_gpu.f90" -I"$wrapper" -L"$wrapper" -L"$installed/lib" \
      -lxcf03 -lxc -L"$CUDA_PATH/lib64" -lcudart -o nvfortran-device
    LD_LIBRARY_PATH="$wrapper:$LD_LIBRARY_PATH" ./nvfortran-device > "$result/nvfortran-device.log"
  fi
done
printf '%s\n' 'PASS interfaces only; scientific release remains blocked' > "$result/INTERFACES-PASS"
export LD_LIBRARY_PATH="$task_root/stage/opt/devtools/libxc/7.2.1/$partition/cpu-gnu13/lib:/opt/devtools/gcc/13.3.0/lib64"
"$task_root/test-env/bin/python" "$recipe/diagnose_ofr2.py" --source "$task_root/source/libxc-7.2.1" \
  --cpu "$task_root/results/$partition/cpu-grid.npz" --device "$task_root/results/$partition/device-grid.npz" \
  --output "$result/ofr2-reference.json" > "$result/ofr2-reference.log" 2>&1
