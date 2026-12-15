# Revision in qualification

The owner requested DSPRHBM CPU-only installation, GPU CUDA-only installation, and a relative M80 -> M40 directory symlink instead of module aliasing. Original binaries remain unchanged. The revised private installation is not yet qualified. The prior accepted delivery is recorded below.

# Libxc 7.2.1 preinstallation qualification — 2026-12-15

Five partitions completed actual builds, SIF/native export and private administrator installation qualification. At the owner's request, 8A100M80 reuses 8A100M40 artifacts without an independent Libxc build or scientific test. No public installation was written and saiuser01 was not used.

## Delivery and installation

Unified directory on SAI:
`/org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/unified-bundle`

It contains release.json, export.py, install-libxc-7.2.1.sh, bilingual reports, recipe documentation, raw qualification evidence and SHA256SUMS. The manifest references five immutable SIFs under the project runs directory; retain those images during installation.

The administrator runs on SAI:
```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/unified-bundle
bash install-libxc-7.2.1.sh check
bash install-libxc-7.2.1.sh install
```
The default is check-only; only install writes public paths. The script verifies the manifest, images and extracted files, refuses conflicting existing installations or modules, and does not change defaults.

Library prefixes: `/opt/devtools/libxc/7.2.1/<built-partition>/{cpu,cuda}-gnu13`.
Modules: `/opt/modules/modulefiles/devtools/libxc/7.2.1-{cpu,cuda}-auto.lua`.
Modules select the library by SLURM_JOB_PARTITION and check the actual CPU model; M80 selects the M40 prefix.
```bash
module use /opt/modules/modulefiles/devtools
module load libxc/7.2.1-cpu-auto
# Applications with explicit Libxc host/device initialization may instead use:
# module load libxc/7.2.1-cuda-auto
```
GNU Fortran uses the standard include/lib directories. NVHPC 26.3 uses the separate include/lib under LIBXC_NVFORTRAN_ROOT. Their .mod files are not interchangeable. CUDA applications must explicitly select XC_FLAGS_ON_HOST or XC_FLAGS_ON_DEVICE; linking a CUDA library alone does not establish GPU execution.

## Partition qualification

| Partition | Native CPU target | Upstream CPU/CUDA tests | Build/recovery jobs | Private administrator qualification |
| --- | --- | --- | --- | --- |
| DSPRHBM | sapphirerapids, AVX-512 | 24/24; no CUDA | 3650987, 3651220 | 3651313, 3653705 |
| 4V100 | znver4, AVX-512 | 24/24, 20/20 | 3651069 → 3653231 | 3653704 |
| 16V100 | znver3, AVX2 | 24/24, 20/20 | 3652395 | 3658434 |
| 8A100M40 | znver3, AVX2 | 24/24, 20/20 | 3652399 | 3658435 |
| 8V100V0 | skylake-avx512, AVX-512 | 24/24, 20/20 | 3661463 | 3664025 |
| 8A100M80 | Reuses M40 | No independent Libxc tests | No independent build | Module alias reuse; no independent test |

Each built partition used native optimization on an actual compute node and compiled at the final prefix inside a SIF overlay, followed by immutable SIF and native export validation. All listed administrator jobs completed successfully. The final private directory is the sibling private-unified; each exported partition matches its accepted inventory. The first four partitions retain prior administrator evidence for identical image hashes and file inventories. The new 8V100V0 build was revalidated in the final private directory, including identical-install reruns and module load/unload.

Job 3661463 used 12 CPU cores and 92 GiB associated with two GPUs, compiling six files in parallel and completing the build plus all three qualification routes in 59 minutes 16 seconds. MaxRSS was 32,438,952 KiB (about 30.94 GiB). This is not a controlled paired compilation benchmark. 8V SIF SHA256: `2b7cbc3f15da140759f48f932d8920c279e340f92f39981b3af48d85f41f3529`.

M80 hardware evidence comes from the original lscpu log of historical GPU4PySCF job 3618932: 8a100m80n01 and the M40 build node both use AMD Ryzen Threadripper PRO 5975WX 32-Cores with AVX2. This provides hardware context, not independent M80 Libxc numerical qualification. The manifest records reuse separately in partition_aliases; modules retain the exact CPU-model guard. GCC 13 identifies the actual 4V100 9950X3D as znver4; compiler target names do not establish physical CPU generation.

## Interfaces, numerical checks and scope

- GCC/GFortran 13.3.0, CUDA 12.4.1 and NVHPC 26.3; shared CPU/CUDA libraries with MAXORDER=4 and native SM70/SM80 device images.
- Actual C/C++, GNU and separate NVHPC Fortran consumers passed. GPU partitions include real device allocation, copies and Libxc device calls. CPU/CUDA CMake consumers passed 3/3 and 5/5 respectively.
- The common suite covers 12 LDA/PBE/HSE06/LC-wPBE/SCAN/TPSS functionals, both spin modes and 404 arrays, with derivatives checked according to capabilities and unchanged tolerances. The worst GPU device tolerance ratio was about 0.04870, below the failure threshold of 1; 8V reached 0.03104.
- HSE06 checks cover the Libxc contribution, not complete exact exchange or end-to-end ABACUS beta15/CP2K qualification. Multinode execution, arbitrary functionals and other Fortran compilers were not covered.

## Source, cloud recipe and preserved records

Official 7.2.1 source commit: f5607cc42224b6bfcba61c04d938f4fbee918cc9. Archive SHA256: fc85672f1bc617152075732e64590fc5120526d726a4aa9b6b8489a341783455. Flags use -O3 -march=native -mtune=native, without fast-math and with floating-point contraction disabled. Upstream functionals were not modified.

The reusable recipe is in AI4SAI/sai-hpc-software, branch Stardust0831/libxc-7.2.1-sif, directory deployment/libxc-7.2.1. Build snapshot r10 corresponds to 81b6d6b; delivery snapshot r11 with M80 reuse corresponds to 8ac8768. Thirteen targeted Python tests and twelve simulated Lua module scenarios passed; both cloud CI runs for 8ac8768, 49501826277 and 49501826195, succeeded. Commit author and committer were verified as Jiacheng Xu / Stardust0831.

The synthetic low-density, zero-gradient OFR2 high-derivative diagnostic remains recorded: both CPU and GPU can differ from upstream high-precision references. It does not block preinstallation under the owner's scope, and no upstream functional was changed. Old 8V job 3652418 timed out; 3658688 failed to mount a corrupted overlay. Read-only fsck evidence is preserved and that cache was not reused. Administrator attempt 3663780 on n14 produced no qualification output and its diagnostic step hit a Slurm launch error; it was cancelled and replaced by 3664025. Other historical interface, memory and read-only-container failures and recoveries remain in CONTINUE.md and the original project runs.
