#!/usr/bin/env bash
set -euo pipefail
# Check the indexed graph interface without compiling CUDA or running inference.
# This entry point is also usable against an extracted SDK on a CPU host.
if [[ ${1:-} == --check-indexed-sdk ]]; then
  : "${DEEPMD_ROOT:?}"
  exec g++ -std=c++14 -fsyntax-only -I"$DEEPMD_ROOT/include/deepmd" -x c++ - <<'CPP'
#include "DeepPot.h"
#include <cstdint>

void check(deepmd::DeepPot& pot, double* output, const std::int64_t* types,
           const std::uint32_t* sources, const float* edges, const std::int64_t* rows,
           const std::int64_t* order, const double* coord, const double* cell,
           std::int64_t atoms, std::int64_t storage) {
  (void)deepmd::canonical_index_width(atoms);
  (void)pot.has_long_range();
  pot.compute_canonical_graph_gpu(output, output, nullptr, output, types,
      sources, DP_CANONICAL_INDEX32, edges, rows, rows, order, coord,
      nullptr, nullptr, cell, atoms, atoms, storage, nullptr);
}
CPP
fi
: "${INSTALL_PREFIX:?}" "${BUILD_JOBS:?}" "${GPUMD_CUDA_ARCH:?}"
cd /workspace/source/src
test -s makefile
# Upstream replaced the single LICENCE file with LICENSES/ in newer revisions.
# Archive the pinned tree, preserving every license and its original name.
license_paths=()
for name in LICENCE LICENSE LICENSES; do
  if git -C /workspace/source cat-file -e "HEAD:$name" 2>/dev/null; then
    license_paths+=("$name")
  fi
done
if (( ${#license_paths[@]} == 0 )); then
  echo 'Pinned GPUMD source contains no recognized license files' >&2
  exit 2
fi
# Native compilation starts only after source-layout validation.
# Never silently lose a feature if upstream changes its build interface.
grep -Rq 'USE_DEEPMD' force
grep -Rq 'USE_PLUMED' measure
flags="-std=c++14 -O3 -arch=sm_$GPUMD_CUDA_ARCH -DUSE_DEEPMD -DUSE_PLUMED -Xcompiler=-march=$GPUMD_CPU_ARCH,-mtune=$GPUMD_CPU_ARCH"
includes="-I./ -I$DEEPMD_ROOT/include/deepmd -I$GPUMD_PLUMED_PREFIX/include"
links="-L$DEEPMD_ROOT/lib -L$GPUMD_PLUMED_PREFIX/lib -Xlinker=-rpath -Xlinker=$DEEPMD_ROOT/lib -Xlinker=-rpath -Xlinker=$GPUMD_PLUMED_PREFIX/lib -Xlinker=-rpath-link -Xlinker=$GPUMD_SYSTEM_BLAS_PATH"
libraries='-lcublas -lcusolver -lcufft -ldeepmd_cc -ldeepmd_c -lplumed -lplumedKernel'
executables=(gpumd nep)
if grep -q '^gnep:' makefile; then executables+=(gnep); fi
mkdir -p "$INSTALL_PREFIX/bin" "$INSTALL_PREFIX/share/sai" "$INSTALL_PREFIX/share/gpumd/src"
printf '%s\n' "CFLAGS=$flags" "INC=$includes" "LDFLAGS=$links" "LIBS=$libraries" \
  > "$INSTALL_PREFIX/share/sai/build-options.txt"
make -j "$BUILD_JOBS" "CC=nvcc" "CFLAGS=$flags" "INC=$includes" \
  "LDFLAGS=$links" "LIBS=$libraries" "${executables[@]}"
for name in "${executables[@]}"; do
  install -m 0555 "$name" "$INSTALL_PREFIX/bin/$name"
done
printf '%s\n' "${executables[@]}" > "$INSTALL_PREFIX/share/sai/executables.txt"
# NEP JIT requires source at runtime. Keep the full small source/header tree,
# not build objects or a hardcoded reference to /workspace/source.
# Build options are Make command-line overrides, not source edits. Refuse to
# discard any tracked change, then archive the already verified commit's src
# tree instead of traversing the mutable overlay directory (tar's '.' changed
# during the real build). Both archive and extraction failures remain fatal.
git -C /workspace/source diff --quiet HEAD -- src
source_tree=$(git -C /workspace/source rev-parse HEAD:src)
# Binary names match only the src root: newer upstream uses main_nep/nep/.
git -C /workspace/source archive --format=tar "$source_tree" | \
  tar --exclude='*.o' --exclude='*.obj' --anchored --exclude=gpumd --exclude=nep --exclude=gnep \
      -xf - -C "$INSTALL_PREFIX/share/gpumd/src"
printf '%s\n' "$source_tree" > "$INSTALL_PREFIX/share/sai/jit-source-tree"
# Package the upstream license paths validated before compilation.
git -C /workspace/source archive --format=tar HEAD -- "${license_paths[@]}" | \
  tar -xf - -C "$INSTALL_PREFIX/share/gpumd/"
python3 /control/gpumd_science.py prepare /workspace/source "$INSTALL_PREFIX/share/sai/cases"
