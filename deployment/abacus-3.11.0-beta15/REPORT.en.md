# ABACUS beta15 with public Libxc 7.2.1: four-partition delivery

Verified at 2026-12-15 23:45 Beijing time.

4V100, 8V100V0, DSPRHBM and 16V100 passed compilation, scientific qualification, native export and private administrator installation acceptance. They are ready for administrator installation. Public /opt was not written and saiuser01 was not used. A100 remains unqualified and excluded.

| Partition | Build job | Actual GPU XC | Private native rehearsal |
| --- | --- | --- | --- |
| 4V100 | 3671637 | 3672214, passed | 3672607, two nodes, 5/5; existing evidence reread and reused |
| 8V100V0 | 3671629 | 3672220, passed | 3672608, two nodes, 5/5; existing evidence reread and reused |
| DSPRHBM | 3671631 | CPU partition, not applicable | 3672609, two nodes, 3/3; existing evidence reread and reused |
| 16V100 | 3671640 | 3672234, passed | 3673712, 16v100n05/06, two nodes, 5/5; newly executed |

Pinned source: v3.11.0-beta15, e592db8e9651bd2eb69a571c3cc9728418f03267. Recipe fingerprint: 0c1edb01046cc5ff9c87644db50f7f742b315d2dc2dd06dee64e34b34c113b60. Each partition was built on compute nodes with native CPU optimization; V100 binaries target SM70. The existing public Libxc 7.2.1 layout was retained without reinstalling or modifying it.

The existing verifier independently accepted 16V100 multinode job 3673606, cuSOLVERMp/NCCL 3673607, HSE 3673609, recovered PW 3673642 and recovered DeePKS 3673643. Build, XC and new acceptance allocations used the owner's requested rush-1o2gpu QOS; the existing build and XC jobs were updated in place without resubmission.

SIF qualification compared PBE, LDA and HSE with device_xc cpu/gpu in the same program, using a test-only audit library to prove actual device-pointer calls into public Libxc. The maximum 16V100 differences were 1.6371e-11 eV in energy, 5.8e-9 eV/Å in forces and 9.93e-8 kbar in stress, within the original acceptance limits. Native rehearsal covered PW, HSE, DeePKS and, on GPU partitions, cuSOLVERMp/NCCL. The largest verified native energy error across the four partitions was 7.13371e-8 eV, below 1e-5 eV. Module load/unload and resolution of public Libxc and private LibTorch/NEP libraries passed. Native rehearsal was neither a second GPU XC pointer audit nor proof of public installation.

The full package used the same installer to extract all four partitions privately and verify their files. The previous three partitions did not repeat compute jobs: their frozen admin-three-r1 results were reread by the original verifier and inherited only after confirming identical images, scientific evidence, runtime inventories, modules, native references and installer scripts. The acceptance record explicitly includes inherited_from. Only new 16V100 job 3673712 was submitted. The old package remains frozen. Fourteen installer and evidence-inheritance tests passed. Both original 8c68e7b4 CI runs 49567030136/49567030075 and acceptance-code fe55707d CI runs 49578507755/49578507485 succeeded.

## Administrator installation

Complete package:
`/org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-four-r1`

Retain the entire directory, including images/, evidence/ and manifests. An administrator with destination write permissions should run:

```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-four-r1
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

Application location:
`/opt/apps/abacus/abacus-release-v3.11.0-beta15-ge592db8e9651-r0c1edb01046c/{4V100,8V100V0,DSPRHBM,16V100}`

Module: `/opt/modules/modulefiles/apps/abacus/3.11.0-beta15-auto`.
Within a matching Slurm allocation, run `module load abacus/3.11.0-beta15-auto` and launch through host mpirun. If the first three partitions were installed from the previous package and still match, this installer reuses them and adds 16V100. Different existing content is rejected; the default version is unchanged.

The module loads Libxc before cuda/12.9.1, giving CUDA 12.9.1 precedence over the CUDA 12.4.1 introduced by Libxc.

## Scope and recovery records

GPU XC requires both `device gpu` and `device_xc gpu`; beta15 defaults device_xc to cpu. Coverage includes LDA/GGA potentials and the semilocal HSE contribution, not all HSE exact exchange: ENABLE_LIBRI_GPU=OFF. Meta-GGA, response kernels and separate force/stress evaluations retain CPU paths. The existing feature profile is preserved; not all optional backends are enabled. OFR2 synthetic-boundary diagnostics are nonblocking by the owner's decision, and upstream functionals were not changed.

Initial 16V100 PW 3673608 and DeePKS 3673610 failed with PRTE/srun 61440 during MPI startup for the system reference warmup, before ABACUS calculations. Logs were retained. After temporarily excluding some nodes involved in those allocations, recovery jobs 3673642/3673643 passed on n05/06 and n58/60 without binary changes. This does not establish hardware faults on every excluded node.

Earlier 4V/8V PRTE startup failures, 8V recovery after excluding n02, and pre-calculation private rehearsal failures 3672583/84/85 caused by the checker's incorrect libnep.so name remain recorded; the correct library is libnep_cpu.so. Raw logs are under the project's runtime-tests/, admin-three-r1-rehearsal/ and admin-four-r1-rehearsal/.

release.json has no pending_partitions; runtime-plan.json pins runtime files; evidence/ pins scientific and GPU XC evidence; private-install-acceptance.json distinguishes newly executed and inherited native results. release.json SHA-256: 9259a1e7f03f3e3e44441a9560eaf315ee04801cc3678c390871bea850277b6c.

Reusable cloud recipe: AI4SAI/sai-hpc-software, branch Stardust0831/abacus-beta15-libxc721, deployment/abacus-3.11.0-beta15. No main merge or public module publication was performed.
