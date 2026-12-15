# ABACUS beta15 with public Libxc 7.2.1: delivery report

Verified at 22:44 Beijing time, 2026-12-15.

Ready to install: 4V100, 8V100V0 and DSPRHBM. The 16V100 build 3671640 remains queued for Priority, and its dependent GPU XC job 3672234 is waiting; this package excludes that partition. A100 is unqualified and excluded.

| Partition | Build job | Actual GPU XC | Private administrator native rehearsal |
| --- | --- | --- | --- |
| 4V100 | 3671637, passed | 3672214, passed | 3672607, two nodes, 5/5 |
| 8V100V0 | 3671629, passed | 3672220, passed | 3672608, two nodes, 5/5 |
| DSPRHBM | 3671631, passed | CPU partition, not applicable | 3672609, two nodes, 3/3 |

Pinned source: v3.11.0-beta15, e592db8e9651bd2eb69a571c3cc9728418f03267. Recipe fingerprint: 0c1edb01046cc5ff9c87644db50f7f742b315d2dc2dd06dee64e34b34c113b60. Each partition was built on compute nodes using native CPU optimization; GPU binaries target SM70. The existing public Libxc 7.2.1 layout is retained.

All three partitions passed the existing PW, HSE, DeePKS and MPI multinode acceptance; V100 additionally passed cuSOLVERMp/NCCL. SIF GPU XC qualification compared PBE, LDA and HSE with device_xc cpu/gpu in the same binary, using a test-only audit library to prove actual device-pointer calls into public Libxc. After private extraction, native binaries on physical nodes repeated PW, HSE, DeePKS and, on GPU partitions, cuSOLVERMp/NCCL cases. The maximum native energy difference against references was approximately 7.14e-8 eV, below the 1e-5 eV limit. Native module load/unload, Libxc paths and private LibTorch/NEP dynamic-library resolution passed.

Thirteen installer integrity tests passed. The private rehearsal used the same administrator installer, with only the application prefix replaced in the module. Public /opt was untouched and saiuser01 was not used. Private acceptance does not mean public installation has occurred.

## Administrator installation

Complete package on SAI:
`/org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-three-r1`

An administrator with write access to the destination directories should run the commands below. Retain the entire package including images/evidence; do not copy install.sh alone.

```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-three-r1
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

Installation:
`/opt/apps/abacus/abacus-release-v3.11.0-beta15-ge592db8e9651-r0c1edb01046c/{4V100,8V100V0,DSPRHBM}`

Module: `/opt/modules/modulefiles/apps/abacus/3.11.0-beta15-auto`. Within a matching Slurm allocation, run `module load abacus/3.11.0-beta15-auto` and launch with host mpirun. The module reports a missing installation on 16V100 until that directory is delivered; it never falls back to another partition. The installer refuses to overwrite different content and leaves the default version unchanged.

The module loads Libxc before cuda/12.9.1. Native ldd confirmed that CUDA 12.9.1 takes precedence over the CUDA 12.4.1 path introduced by the Libxc module.

GPU XC requires both `device gpu` and `device_xc gpu` in INPUT; beta15 defaults device_xc to cpu. GPU XC covers LDA/GGA potentials and the semilocal HSE contribution, not all HSE exact exchange: ENABLE_LIBRI_GPU=OFF. Meta-GGA, response kernels and separate force/stress evaluations retain CPU paths. The existing feature profile is retained; not every optional backend is enabled. OFR2 synthetic-boundary diagnostics are nonblocking, and upstream functionals were not changed.

## Evidence and recovery

The package's release.json explicitly lists delivered and pending partitions; runtime-plan.json pins runtime files; evidence/ pins scientific acceptance, GPU XC and inventories; private-install-acceptance.json records independently reread native results. Raw jobs, logs and failures remain under this project's runtime-tests/ and adjacent admin-three-r1-rehearsal/.

Earlier 4V/8V multinode failures occurred during PRTE startup. Explicitly excluding 8v100v0n02 allowed 8V to pass on n03/04 without binary changes. The first private rehearsal jobs 3672583/3672584/3672585 stopped before calculations because the checker expected libnep.so; the actual correctly loaded dependency is libnep_cpu.so. Correcting the checker produced the passing jobs above. Two submissions were rejected before allocation by SAI memory/QOS policy; diagnostics are retained and the requests were corrected to the single-GPU QOS.

Reusable cloud recipe: AI4SAI/sai-hpc-software, branch Stardust0831/abacus-beta15-libxc721, deployment/abacus-3.11.0-beta15. No main merge or public module publication was performed.
