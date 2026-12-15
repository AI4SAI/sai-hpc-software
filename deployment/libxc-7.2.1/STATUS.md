# Qualification status — 2026-12-15 03:36 UTC

A CPU pilot manifest has been prepared; full GPU SIF partition delivery is in progress.
No public installation has been performed.

## Latest owner decision: OFR2 does not block deployment

The 03:36 UTC records below remain historical evidence. Their OFR2 release-blocking
conclusion is superseded by the owner's decision. Deployment gates are builds, upstream
tests, interfaces, real GPU calls and common functionals (LDA/PBE/HSE06/LC-wPBE/SCAN/TPSS).
The synthetic OFR2 boundary grid is additional diagnostics; upstream numerical stability
is outside this deployment repair scope. Failure evidence is retained. Common-functional
tolerances and derivative orders remain unchanged, and Libxc source is unmodified.
HSE06 checks cover only the Libxc contribution.

## New evidence

- Native-reference interface jobs **3651940 (4V100)** and **3651941 (8A100M40)** completed
  successfully. CPU CMake consumers passed 3/3 and CUDA CMake consumers passed 5/5.
  CUDA C/C++ allocated real device pointers and checked analytic LDA energy through fourth
  derivatives. GNU and NVHPC Fortran CPU/host and real GPU LDA calls passed. Both SM70 and
  SM80 device images were present. These native results do not qualify the SIF/export route.
- Fixed the diagnostic's mixed GNU/NVHPC module working directories and GNU Fortran pointer
  array argument error. Failed jobs 3651921, 3651923, 3651934 and 3651933 are retained.
  The SIF recipe now includes C/C++ device tests and passes whole contiguous arrays to the
  Fortran GPU interface. The strict numerical comparison still prevents a PASS receipt.
- Upstream `eval_reference.py`, evaluated at 50/100/200 digits, gives the same unpolarized
  OFR2 `v2sigma2` value `-1.2259709852791039e10` at density `1e-8`, zero sigma and zero lapl.
  CPU returns `-6.7136992701054555e13` and GPU returns `1.5385560827325e14`. The CPU reference
  therefore also loses high-derivative accuracy at this boundary point. The error grows
  approximately as density to the minus fourth power, supporting a cancellation hypothesis;
  complete root-cause analysis and a stabilized implementation remain outstanding.
- The oracle uses the same pinned source and was checked in real V100/A100 jobs with the
  actual library parameters available. `diagnose_ofr2.py` is diagnostic only and does not
  change tolerances or release status. Evidence is under the native task root at
  `results/{4V100,8A100M40}/interfaces-{3651940,3651941}/ofr2-reference.json`.
- The CPU pilot demonstrates packaging and interfaces, not accuracy of these OFR2 boundary
  derivatives. It remains a pilot, not the final general-purpose deployment. No ABACUS/CP2K
  end-to-end qualification has been performed.
- SIF job 3651069 and native 8V100V0 build 3649738 remain running, with dependent acceptance
  3650213 pending. No build was duplicated. The next continuation in the same chat is set
  for 04:15 UTC / 12:15 Beijing time.

## Native optimization check

Recorded on actual compute nodes with `gcc -march=native -Q --help=target`.
Enabled instruction sets do not establish a measured performance improvement.

| Partition | GCC native architecture | AVX2 | AVX512F | Full SIF route |
| --- | --- | --- | --- | --- |
| DSPRHBM | sapphirerapids | on | on | CPU workflow passed; accuracy limits above |
| 16V100 | znver3 | on | off | incomplete |
| 4V100 | znver4 | on | on | building |
| 8V100V0 | skylake-avx512 | on | on | incomplete |
| 8A100M40 | znver3 | on | off | incomplete |
| 8A100M80 | untested | untested | untested | incomplete |

## SIF workflow

- DSPRHBM pilot **3650987** passed 24/24 upstream tests and overlay acceptance,
  then failed NVHPC initialization in the immutable SIF because its home was
  read-only. Requalification **3651220**, snapshot r5, passed SIF and exported
  native C/C++/GNU/NVHPC Fortran consumers and all 484 numerical arrays.
  The original r1 image and all failed logs were preserved; no Libxc recompilation
  was needed. Trial 3651193 used an incorrect compiler option and was superseded.
- 4V100 pilot **3651069** was submitted from frozen snapshot
  `operations/libxc-7.2.1-sif-20261215-r3`, with one compiler process.
- Runs are under `/org/org-open-sai/proj-sai-hpc-software/runs/`, named
  `libxc721-sif-20261215-r1-DSPRHBM` and `libxc721-sif-20261215-r3-4V100`.
- Intermediate r2 was rejected before allocation: its six-hour request exceeded
  the GPU QoS four-hour limit. The recipe now requests four hours for GPU and
  three hours for CPU jobs.
- Administrator rehearsal **3651313** passed: private export, identical-copy
  rerun, module load/unload and native consumers. The CPU pilot bundle is under
  `tasks/libxc-7.2.1-sif-delivery-20261215/cpu-pilot` in the SAI project.
  GPU SIF acceptance is still pending.

## Separate native reference builds

These do not qualify the SIF workflow. Evidence is retained under
`/org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-native-20261215`.

- CPU builds on DSPRHBM, 16V100, 4V100, 8V100V0 and 8A100M40 each passed all
  24 upstream CTest groups. DSPRHBM extended acceptance passed in job 3649939.
- 4V100 CUDA build 3649855 passed upstream tests. Extended acceptance 3649941
  failed the CPU/device comparison for OFR2 exchange at zero gradient:
  `v2sigma2` and `v3rhosigma2`, both spin modes, 48 values in total.
  Unpolarized `v2sigma2[0,0]` was about `-6.7136992701e13` on CPU and
  `1.5385560827e14` on GPU. Energy and first-derivative arrays passed this grid
  comparison; other inputs and the root cause remain unverified. The tolerance
  has not been relaxed. This result blocks GPU qualification.
- 16V100 native CUDA build 3649844 ended `OUT_OF_MEMORY`, with Slurm MaxRSS
  13,902,936 KiB. New GPU SIF builds compile serially.
- A100 build 3649856 passed, but acceptance 3649943 reproduced the same OFR2
  device mismatch. Other partition acceptance remains incomplete. Queued native
  M80 jobs 3649739 and 3650214 were cancelled after switching to the SIF workflow;
  no M80 coverage is claimed.

## Recipe checks

All seven deployment/requalification tests and shell syntax checks passed. Initial full local testing
ran 1,558 tests with three failures, 17 errors and 44 skips. The unchanged
baseline suite (1,553 tests) produced the identical failed/error test set,
including filesystem permissions, restricted group ownership changes, and an
existing check rejecting checkout paths under `/tmp`. The full suite did not pass.
The initial cloud commit passed both Actions validation workflows
([CP2K](https://github.com/AI4SAI/sai-hpc-software/actions/runs/49451096265),
[HPC software](https://github.com/AI4SAI/sai-hpc-software/actions/runs/49451096268)).

`prepare.py` requires successful Slurm completion and all three runtime
acceptance receipts. Failed numerical comparisons cannot produce an accepted
release manifest.
