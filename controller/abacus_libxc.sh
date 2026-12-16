#!/usr/bin/env bash
# Sourced by the build and module setup; the caller supplies a frozen selection.
abacus_libxc_module=libxc/7.0.0-auto
abacus_libxc_root=
abacus_libxc_options=()
case "${2:-default}" in
  default) ;;
  abacus-beta15-libxc721)
    case "${1:?target required}" in
      dsprhbm) abacus_libxc_partition=DSPRHBM; abacus_libxc_backend=cpu; abacus_libxc_cuda=OFF ;;
      4v100-avx512) abacus_libxc_partition=4V100; abacus_libxc_backend=cuda; abacus_libxc_cuda=ON ;;
      16v100-avx2) abacus_libxc_partition=16V100; abacus_libxc_backend=cuda; abacus_libxc_cuda=ON ;;
      8v100v0-avx512) abacus_libxc_partition=8V100V0; abacus_libxc_backend=cuda; abacus_libxc_cuda=ON ;;
      *) echo 'beta15 Libxc selection requires a qualified CPU/V100 target' >&2; return 2 ;;
    esac
    abacus_libxc_module=libxc/7.2.1-$abacus_libxc_backend-auto
    abacus_libxc_root=/opt/devtools/libxc/7.2.1/$abacus_libxc_partition/$abacus_libxc_backend-gnu13
    abacus_libxc_options=("-DLibxc_DIR=$abacus_libxc_root/lib/cmake/Libxc"
                         "-DENABLE_LIBXC_CUDA=$abacus_libxc_cuda")
    ;;
  *) echo 'unknown ABACUS deployment selection' >&2; return 2 ;;
esac
