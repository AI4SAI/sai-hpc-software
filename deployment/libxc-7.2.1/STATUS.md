# Qualification status — 2026-12-15 03:13 UTC

A CPU pilot manifest has been prepared; the full GPU release remains blocked.
No public installation has been performed.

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
