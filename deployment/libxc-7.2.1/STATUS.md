# Libxc 7.2.1 qualification — 2026-12-15 16:55 Beijing

16:55 update: original build 3652418 timed out. Resume 3658688 received 12 CPU cores and 92 GiB but failed before compilation with an overlay I/O error. Read-only filesystem checking confirmed extensive corruption; original evidence is preserved and this cache will not be reused. Fresh-source two-GPU build 3661463 uses six compiler processes and is running on 8v100v0n07 with 12 cores and 92 GiB and a 120-minute limit. CPU compilation has finished; the 24 upstream CPU tests are still executing and CUDA qualification is incomplete. Recipe 81b6d6b passed 12 targeted tests and both cloud CI runs. Follow-up is scheduled for 17:10 Beijing.

DSPRHBM CPU and CPU/CUDA builds for 4V100, 16V100 and 8A100M40 have passed SIF, native export and private administrator installation qualification and are ready for delivery on these four partitions. 8V100V0 is still building; M80 reuses M40 as requested by the owner. No public installation has been performed. The synthetic OFR2 boundary diagnostic does not block preinstallation.

## Acceptance scope

Checks cover compilation, unmodified upstream tests, C/C++, GNU 13.3 and NVHPC 26.3 Fortran, real GPU calls, and LDA/PBE/HSE06/LC-wPBE/SCAN/TPSS. The common suite covers 12 functionals, both spin modes and 404 arrays, retaining original tolerances and supported derivative orders. HSE06 checks cover the Libxc contribution, not full exact exchange or end-to-end ABACUS/CP2K qualification.

The low-density, zero-gradient OFR2 high-derivative issue is retained as an upstream numerical diagnostic. No functional was changed or removed and common tolerances were not relaxed. The owner's latest scope supersedes historical OFR2 release-blocking statements.

## SIF and administrator export

| Partition | Jobs | Status |
| --- | --- | --- |
| DSPRHBM | 3650987, 3651220, 3651313, 3653705 | CPU upstream 24/24; SIF, native export, private administrator copy and module load/unload passed |
| 4V100 | 3651069 → 3653231, 3653704 | CPU upstream 24/24 and CUDA 20/20; overlay, SIF, native export and private administrator installation passed |
| 16V100 | 3652395, 3658434 | CPU upstream 24/24, CUDA 20/20; three qualification routes and private administrator installation passed |
| 8A100M40 | 3652399, 3658435 | CPU upstream 24/24, CUDA 20/20; three qualification routes and private administrator installation passed |
| 8V100V0 | 3652418 → 3658688 → 3661463 | Original timed out; damaged cache preserved; fresh build running; CPU compiled, upstream tests in progress, not qualified |
| 8A100M80 | 3652455 cancelled | Owner-approved reuse of M40 artifacts; no independent tests; module mapping implemented; final packaging pending |

4V100 recovery 3653231 completed successfully on 4v100n21 in 10 minutes 27 seconds and passed the CPU-model check. The pending job's node binding was removed because the original node had a long wait; no duplicate job was submitted. The r7 recipe copies the original overlay to a new directory, preserves old receipts and does not recompile Libxc. SIF and native export passed 404 common arrays, with worst device tolerance ratio 0.0310382. Administrator rehearsals 3653704 (4v100n32, 52 seconds) and 3653705 (d9470n03, 3 seconds) both completed 0:0, passing module load/unload and actual consumers against the private copy.

Project runs: runs/libxc721-sif-20261215-{r1-DSPRHBM,r3-4V100,r7-recovery-4V100,r6-<partition>}. The CPU pilot is tasks/libxc-7.2.1-sif-delivery-20261215/cpu-pilot and contains no GPU partition. The final manifest includes only partitions passing all three acceptance routes and Slurm completion. An administrator manually copies to public paths; this task neither uses saiuser01 nor writes public installations.

## New 16V100 and A100M40 qualification

3652395 (3:05:32) and 3652399 (2:57:36) completed successfully, each passing CPU/CUDA upstream 24/24 and 20/20. Overlay, SIF and exported-native routes passed C/C++, GNU/NVHPC Fortran, real GPU calls and 404 common arrays; worst device tolerance ratios were both 0.0486903. New private installation rehearsals 3658434 (16v100n77, 15 seconds) and 3658435 (8a100m40n01, 10 seconds) passed module load/unload and actual consumers; 3658434 also checked installation idempotence. DSPRHBM/4V100 retain the same qualified SIFs and evidence from 3653705/3653704, without rebuilding.

## Current administrator bundle

SAI path: /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/four-partition-bundle. release.json includes DSPRHBM CPU and CPU/CUDA for 4V100, 16V100 and 8A100M40; this intermediate bundle excludes 8V100V0 and 8A100M80. The owner chose to wait for 8V100V0 qualification before unified delivery, with M80 reusing M40 artifacts. In that directory, the administrator runs sha256sum -c SHA256SUMS, then python3 export.py to check, and finally manually runs python3 export.py --install to copy to public /opt. This task has not performed the public copy. The private rehearsal root is the sibling private-four-partition directory.

4V100 SIF SHA256: da2297a5629e08210aa83ff7e8e7c29d6ea07965b46e0940fe4b2456ef63894b. Retain the SIF files referenced by release.json under project runs. Adding partitions later changes the automatic modules; the current exporter refuses differing modules, so an administrator must separately review module updates rather than overwrite blindly.

## Native references and optimization

Native references do not replace SIF qualification. Evidence is under /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-native-20261215.

- 3652379 (4V100), 3652380 (8A100M40) and 3652381 (8V100V0) completed successfully, each passing 404 common arrays on CPU and CUDA host/device; worst device tolerance ratios were 0.03104, 0.04869 and 0.03104 respectively.
- 3651940 (V100) and 3651941 (A100) passed CPU CMake 3/3 and CUDA CMake 5/5, including real C/C++ device LDA through fourth derivatives, GNU/NVHPC Fortran GPU LDA and SM70/SM80 checks.
- Native CPU builds on DSPRHBM, 16V100, 4V100, 8V100V0 and 8A100M40 each passed 24/24 upstream tests.

| Partition | GCC native architecture | AVX2 | AVX512F |
| --- | --- | --- | --- |
| DSPRHBM | sapphirerapids | Enabled | Enabled |
| 4V100 | znver4 | Enabled | Enabled |
| 8V100V0 | skylake-avx512 | Enabled | Enabled |
| 16V100, 8A100M40 | znver3 | Enabled | Disabled |
| 8A100M80 | Reuses M40 znver3 artifact | Inherited from M40 | Inherited from M40; no independent Libxc tests |

These are compiler settings on actual nodes, not performance measurements. GCC 13's znver4 label does not establish physical CPU generation; modules separately check the measured CPU model.

## Preserved failures and recoveries

OFR2 failures 3649941, 3649943, 3650213 and 3651069 are retained. At density 1e-8 and zero sigma/lapl, unpolarized v2sigma2 is approximately -1.226e10 in upstream 50/100/200-digit references, versus -6.714e13 on CPU and 1.539e14 on GPU; CPU also disagrees with the reference. This boundary high derivative is outside the preinstallation gate.

Native 16V100 job 3649844 ran out of memory; earlier SIF builds used one compiler process. The new two-GPU allocation has 92 GiB and bounded six-way compilation. Read-only SIF NVHPC initialization was fixed using private NVLOCALRC; the incorrect-option attempt 3651193 is retained and 3651220 recovered successfully. Module-directory and Fortran whole-array consumer fixes were verified by 3651940/3651941.

## M80 reuse and remaining qualification

The original lscpu log from historical GPU4PySCF job 3618932 records AMD Ryzen Threadripper PRO 5975WX 32-Cores on 8a100m80n01, matching the M40 Libxc build; both support AVX2. This establishes hardware compatibility context, not M80 Libxc scientific qualification. Source: /home/stardust/gpu4pyscf-191-sm7080-20261214/admin/evidence/logs/water-3618932.log.

The prepare.py --reuse-m80 option records reuse separately in partition_aliases without inventing an M80 build entry. CPU/CUDA modules select the M40 prefix and retain the actual CPU-model check. All 13 targeted Python tests passed. Twelve simulated module scenarios passed in the SAI Lua runtime, covering routing, CPU mismatch rejection, missing partitions and unload; these are not actual M80 compute-node tests.

Both cloud CI runs for parallel-build recipe 81b6d6b (49498990700 and 49498991006) passed. The earlier full local suite had three failures and 17 errors identical to baseline; it is not described as fully passing. After 8V100V0 finishes, CUDA upstream tests, all three qualification routes and private administrator installation still need checking before the unified bundle is generated. Do not duplicate the existing job. The next same-chat continuation is at 17:10 Beijing. OFR2 does not block deployment; public installation remains the administrator's responsibility.
