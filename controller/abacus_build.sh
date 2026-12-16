#!/usr/bin/env bash
set -euo pipefail
target=$1
source "$(dirname -- "${BASH_SOURCE[0]}")/abacus_libxc.sh" "$target" "${2:-default}"
opts=(-DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$INSTALL_PREFIX"
      -DBUILD_TESTING=OFF -DGIT_SUBMODULE=OFF -DENABLE_LIBXC=ON
      -DENABLE_MPI=ON -DENABLE_OPENMP=ON -DENABLE_ELPA=ON
      -DENABLE_NATIVE_OPTIMIZATION=OFF)
# ISA-level values (x86-64-v3/v4) are only valid for -march; -mtune needs a
# micro-architecture name, so it is set separately per target.
cpu_tune=generic
case "$target" in
  dsprhbm)
    cpu_arch=x86-64-v4
    cpu_tune=sapphirerapids
    opts+=(-DUSE_CUDA=OFF)
    ;;
  4v100-avx512)
    cpu_arch=znver4
    cpu_tune=znver4
    opts+=(-DUSE_CUDA=ON -DUSE_CUDA_MPI=ON -DCMAKE_CUDA_ARCHITECTURES=70)
    ;;
  16v100-avx2)
    cpu_arch=znver3
    cpu_tune=znver3
    opts+=(-DUSE_CUDA=ON -DUSE_CUDA_MPI=ON -DCMAKE_CUDA_ARCHITECTURES=70)
    ;;
  8v100v0-avx512)
    cpu_arch=skylake-avx512
    cpu_tune=skylake-avx512
    opts+=(-DUSE_CUDA=ON -DUSE_CUDA_MPI=ON -DCMAKE_CUDA_ARCHITECTURES=70)
    ;;
  a100)
    cpu_arch=x86-64-v3
    opts+=(-DUSE_CUDA=ON -DUSE_CUDA_MPI=ON -DCMAKE_CUDA_ARCHITECTURES=80)
    ;;
  *) exit 2;;
esac
if [[ "$target" != dsprhbm ]]; then
  opts+=(-DENABLE_CUSOLVERMP=ON -DENABLE_CUBLASMP=ON
         -DENABLE_NCCL_PARALLEL_DEVICE=ON)
fi
if [[ -n "$abacus_libxc_root" && "${LIBXC_ROOT:-}" != "$abacus_libxc_root" ]]; then
  echo 'build Libxc root differs from the recorded deployment selection' >&2
  exit 2
fi
opts+=("${abacus_libxc_options[@]}")
# Configuration and compilation execute on the target partition, never on the
# login host. Record GCC's native selection in the build log and use it for
# each independently built image; cpu_arch remains the expected profile label.
printf 'NATIVE_BUILD_PROFILE %s expected=%s\n' "$target" "$cpu_arch"
gcc -march=native -mtune=native -Q --help=target | grep -E 'march=|mtune=|mavx'
opts+=("-DCMAKE_C_FLAGS=-march=native -mtune=native"
      "-DCMAKE_CXX_FLAGS=-march=native -mtune=native")
# Validate the renamed upstream HSE fixture before compiling dependencies or
# ABACUS; both releases and current develop must carry the same reviewed case.
abacus_hse_case=$(python3 /control/abacus_dependencies.py hse-case-source --source /workspace/source)
python3 /control/abacus_dependencies.py stage-pw-cases
source /control/abacus_dependencies.sh
opts+=("${abacus_dependency_options[@]}")
# ABACUS commit 1497232 omits the declarations used by its cuSOLVERMp CUDA
# translation unit; newer upstream sources include these headers. Keep the
# source SHA unchanged while applying the minimal compatibility fix in-recipe.
if [[ "$target" != dsprhbm ]]; then
  sed -i '/#include "source_base\/module_device\/device_check.h"/a #include "source_base/global_variable.h"\n#include "source_base/global_function.h"' \
    /workspace/source/source/source_hsolver/kernels/cuda/diag_cusolvermp.cu
fi
cmake -S /workspace/source -B /workspace/build "${opts[@]}"
if [[ "$full_profile" == 1 ]]; then
  abacus_check_site_mpi /workspace/build/CMakeCache.txt
  abacus_check_site_gpu /workspace/build/CMakeCache.txt
fi
cmake --build /workspace/build --parallel "$BUILD_JOBS"
cmake --install /workspace/build
test -x "$INSTALL_PREFIX/bin/abacus"
# The executable is checked before container_entry.sh writes runtime-env.sh.
# Keep this probe on the final prefix: ABACUS installs libcnpy and other
# in-prefix DSOs under lib/, while the build shell deliberately starts with a
# clean LD_LIBRARY_PATH.  Without this temporary path the build is complete,
# but the post-install probe falsely reports a missing library.
abacus_probe_ld="$INSTALL_PREFIX/lib:$INSTALL_PREFIX/lib64:$INSTALL_PREFIX/dependencies/full/lib:$INSTALL_PREFIX/dependencies/nep/lib:$INSTALL_PREFIX/dependencies/libtorch/lib:${LD_LIBRARY_PATH:-}"
LD_LIBRARY_PATH="$abacus_probe_ld" "$INSTALL_PREFIX/bin/abacus" --info

# Keep a small scientific case inside the single SIF for end-to-end MPI
# acceptance. The runtime controller copies only these input data to its run
# directory; it never expands the upstream source tree on the host. GPU
# targets run it as-is; CPU targets sed the device line to cpu before use.
fixture="$INSTALL_PREFIX/share/sai/smoke-case"
mkdir -p "$fixture/PP_ORB"
cp /workspace/sai-pw-cases/cg/{INPUT,KPT,STRU} "$fixture/"
sed -i 's#../../PP_ORB#./PP_ORB#g' "$fixture/INPUT"
printf '\nkpar 2\nbndpar 1\n' >> "$fixture/INPUT"
cp -L /workspace/source/tests/PP_ORB/{As_dojo.upf,Ga_dojo.upf} "$fixture/PP_ORB/"

# Full-feature benchmark inputs remain small, self-contained data. The HSE
# case exercises LibRI/LibComm and the DeePKS case includes its Torch model;
# neither feature is scientifically certified by the ordinary PW smoke alone.
benchmarks="$INSTALL_PREFIX/share/sai/benchmark-cases"
mkdir -p "$benchmarks/hse/PP_ORB" "$benchmarks/deepks/PP_ORB" "$benchmarks/deepks/Model_ProjOrb"
cp -a "$fixture" "$benchmarks/pw"
cp -L "$abacus_hse_case"/{INPUT,KPT,STRU,result.ref} "$benchmarks/hse/"
cp -L /workspace/source/tests/PP_ORB/{H_ONCV_PBE-1.0.upf,O_ONCV_PBE-1.0.upf,H_gga_6au_60Ry_1s.orb,O_gga_6au_60Ry_1s1p.orb} \
  "$benchmarks/hse/PP_ORB/"
cp -L /workspace/source/tests/09_DeePKS/01_NO_GO_deepks_scf/{INPUT,KPT,STRU,result.ref} "$benchmarks/deepks/"
cp -L /workspace/source/tests/PP_ORB/{C_ONCV_PBE-1.0.upf,H_ONCV_PBE-1.0.upf,C_gga_8au_100Ry_2s2p1d.orb,H_gga_8au_100Ry_2s1p.orb} \
  "$benchmarks/deepks/PP_ORB/"
cp -L /workspace/source/tests/09_DeePKS/Model_ProjOrb/{model_lda_pbe_18.ptg,2au_20Ry_jle.orb} \
  "$benchmarks/deepks/Model_ProjOrb/"
for benchmark in hse deepks; do
  sed -i 's#../../PP_ORB#./PP_ORB#g;s#../Model_ProjOrb#./Model_ProjOrb#g' \
    "$benchmarks/$benchmark/INPUT" "$benchmarks/$benchmark/STRU"
done

# Exercise distinct distributed GPU code paths, not only the PW smoke case.
# All sources and PP/orbital files are copied inside the build overlay; only
# these small input fixtures are installed into the final SIF.
if [[ "$target" != dsprhbm ]]; then
  fixtures="$INSTALL_PREFIX/share/sai/gpu-cases"
  mkdir -p "$fixtures/cusolvermp/PP_ORB" "$fixtures/nccl/PP_ORB"
  # Upstream removed this directory while consolidating GPU tests. Keep the
  # reviewed two-Si cuSOLVERMp regression independent of upstream test layout.
  python3 - "$fixtures/cusolvermp" <<'PY'
import hashlib, json, sys
from pathlib import Path
fixture = json.loads(Path('/control/abacus_cusolvermp_case.json').read_text())
assert set(fixture['files']) == {'INPUT', 'KPT', 'STRU'}
for name, row in fixture['files'].items():
    data = row['text'].encode()
    assert hashlib.sha256(data).hexdigest() == row['sha256']
    (Path(sys.argv[1]) / name).write_bytes(data)
PY
  cp -L /workspace/source/tests/PP_ORB/{Si_ONCV_PBE-1.0.upf,Si_gga_8au_100Ry_2s2p1d.orb} \
    "$fixtures/cusolvermp/PP_ORB/"
  cp /workspace/sai-pw-cases/bpcg/{INPUT,KPT,STRU} "$fixtures/nccl/"
  cp -L /workspace/source/tests/PP_ORB/{As_dojo.upf,Ga_dojo.upf} "$fixtures/nccl/PP_ORB/"
  for gpu_case in cusolvermp nccl; do
    sed -i 's#../../PP_ORB#./PP_ORB#g' "$fixtures/$gpu_case/INPUT" "$fixtures/$gpu_case/STRU"
    sed -i -E '/^[[:space:]]*(ks_solver|device|kpar|bndpar)[[:space:]]/d' \
      "$fixtures/$gpu_case/INPUT"
  done
  printf '\nks_solver cusolvermp\ndevice gpu\nkpar 1\nbndpar 1\n' >> "$fixtures/cusolvermp/INPUT"
  printf '\nks_solver bpcg\ndevice gpu\nkpar 1\nbndpar 2\n' >> "$fixtures/nccl/INPUT"
fi
