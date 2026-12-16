# Libxc 7.2.1 simplified installation bundle — 2026-12-15

Under the owner's latest decision, DSPRHBM installs only CPU Libxc, the four built GPU partitions install only CUDA Libxc, and 8A100M80 reuses M40 through a relative directory symlink. GNU/NVHPC Fortran interfaces remain included. Libraries were not rebuilt and no public installation was performed.

## Installed layout

```text
/opt/devtools/libxc/7.2.1/
├── DSPRHBM/cpu-gnu13/
├── 4V100/cuda-gnu13/
├── 16V100/cuda-gnu13/
├── 8V100V0/cuda-gnu13/
├── 8A100M40/cuda-gnu13/
└── 8A100M80 -> 8A100M40
```

Each backend includes headers, lib/libxc.so, lib/libxcf03.so, lib/cmake/Libxc, lib/pkgconfig, bin, and separate fortran/nvhpc26.3/include and lib directories. These are shared libraries; GNU and NVHPC .mod files are not interchangeable. CUDA Libxc supports both Host and Device execution with the appropriate application initialization.

The two modules live under /opt/modules/modulefiles/devtools/libxc/: 7.2.1-cpu-auto.lua is only for DSPRHBM, and 7.2.1-cuda-auto.lua is for GPU partitions. Modules form paths directly from SLURM_JOB_PARTITION, without M80-to-M40 alias translation, and retain the exact CPU-model guard. The installer creates the relative directory symlink. Module loading still requires a job on a matching compute partition.

## Administrator installation

New directory: /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/minimal-bundle.
The old unified-bundle remains as historical evidence; use the new directory.

```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/minimal-bundle
bash install-libxc-7.2.1.sh check
bash install-libxc-7.2.1.sh install
```

The default only checks; install explicitly writes public paths. The exporter verifies SIFs and inventories, extracts only selected backends, refuses conflicting directories/modules/symlinks, and permits identical reruns. Defaults are unchanged and saiuser01 is not used. The public /opt/devtools/libxc/7.2.1 directory did not exist when checked. Retain the five original SIFs referenced by the manifest during installation.

## Qualification evidence

| Partition | Selected installation | Original SIF build/recovery | Prior administrator qualification |
| --- | --- | --- | --- |
| DSPRHBM | CPU | 3650987, 3651220 | 3651313, 3653705 |
| 4V100 | CUDA | 3651069 → 3653231 | 3653704 |
| 16V100 | CUDA | 3652395 | 3658434 |
| 8A100M40 | CUDA | 3652399 | 3658435 |
| 8V100V0 | CUDA | 3661463 | 3664025 |
| 8A100M80 | Symlink to M40 | No independent build | No independent Libxc test |

Original SIF builds passed 24/24 CPU upstream tests and, on GPU partitions, 20/20 CUDA tests, plus overlay/SIF/native export qualification. Original GPU SIFs retain CPU libraries as historical references; the new package does not extract them. Selected payloads match the original accepted inventories exactly. All five partitions were exported into private-minimal and the identical-install rerun passed.

New job **3665063** completed **0:0 in 11 seconds on 8a100m40n01**. It checked that GPU partitions lack cpu-gnu13, DSPRHBM lacks cuda-gnu13, M80 is a relative symlink, and M40/M80 paths reference the same file. Actual Lmod load/unload passed for M40 and a simulated M80 partition name. Rejecting the CPU module on a GPU partition was an intentional negative test; that logged error is not an acceptance failure.

The same M40 job ran real C/C++, GNU/NVHPC Fortran and GPU consumers through the M80 directory symlink. CUDA Host and Device each passed 404 common arrays, with worst tolerance ratios 0.00018110 and 0.04869028 respectively (failure threshold 1). The CPU numerical reference came from the old qualified private directory solely for testing; it is not a dependency of the new GPU installation. This was not a physical M80 node test. Historical M80 hardware job 3618932 recorded the same Threadripper PRO 5975WX model as the M40 build; the CPU-model guard remains enabled.

Fourteen targeted Python tests and ten Lua module scenarios passed. Both cloud CI runs for code 39ea74cf7f32566d9edbf868d1ffb83f222455ca, 49519474126 and 49519474250, succeeded. The frozen recipe is r12-minimal; the cloud branch is Stardust0831/libxc-7.2.1-sif, directory deployment/libxc-7.2.1. Author and committer were verified as Jiacheng Xu / Stardust0831.

## Compilation use and scope

Official Libxc 7.2.1 source commit: f5607cc42224b6bfcba61c04d938f4fbee918cc9; archive SHA256: fc85672f1bc617152075732e64590fc5120526d726a4aa9b6b8489a341783455. GCC/GFortran 13.3, CUDA 12.4.1 and NVHPC 26.3; MAXORDER=4 and SM70/SM80. Native -march=native, no fast-math and floating-point contraction disabled. DSPRHBM/4V100/8V100V0 use AVX-512; 16V100/M40 use AVX2.

ABACUS beta15 can link one CUDA Libxc and select Host/Device XC with ENABLE_LIBXC_CUDA. Current CP2K development supports CUDA Libxc; integration requires explicit options and updating the old dependency-selection recipe. Exported CMake Fortran targets default to GNU interfaces; compiling CP2K with nvfortran still requires separate NVHPC configuration rather than mixing GNU .mod files by merely loading the module.

This qualifies Libxc installation and consumers, not end-to-end ABACUS/CP2K applications. The common suite includes 12 LDA/PBE/HSE06/LC-wPBE/SCAN/TPSS functionals, both spin modes and 404 arrays; HSE06 does not cover complete exact exchange. Synthetic OFR2 boundary high derivatives remain diagnostic only and do not block preinstallation; upstream functionals and tolerances were not changed. Historical failures, recoveries and original delivery records remain in the original runs, unified-bundle and CONTINUE.md.
