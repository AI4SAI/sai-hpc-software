# CP2K cuSOLVERMp Daily acceptance

The production path is `daily.yml` → `daily_relay.py` → `ci.py` →
`cp2k_acceptance.py submit/monitor` → `software_controller.py publish`.
The CP2K-only workflow uses the same acceptance controller. A successful build or
ELPA test alone cannot satisfy the GPU scientific gate. Publication reparses the
original evidence with the frozen controller before accepting it.

DSPRHBM retains seven ENERGY_FORCE cases on one and two MPI nodes. The three GPU
targets (4V100, 16V100 and 8V100V0) additionally run 192-atom/64-water standard SL,
standard CUSOLVER and direct generalized CUSOLVER diagonalization. These use the
same pinned basis, potentials and geometry as the existing large water case.
GPU acceptance therefore requires 20 calculations; CPU acceptance requires 14.

Each allocation requests two nodes, two MPI ranks and one rank per node. Each GPU
node requests one V100; individual calculations use either the first node/rank or
both nodes/ranks. OMP remains one thread on GPUs and two on DSPRHBM. Wall time is
60 minutes by default. CPU affinity and allocated CPU counts retain the existing
partition contract. These checks do not establish performance at production size
or correctness of complex-valued generalized problems.

The unchanged tolerances are `1e-6 Ha` for energy and `1e-5 Ha/Bohr` for every
force component. In addition to single/two-node consistency, both cuSOLVER modes
must agree with the SL reference; SL must agree with OT. Positive
`cp_fm_diag_cusolver` and `cp_fm_general_cusolver` call counts prove the selected
paths ran. `NCCL_DEBUG=INFO` records completed `ncclCommInitRank` initialization
for every expected rank, node, GPU PCI address and communicator. Child communicator
splits, missing ranks or a different GPU cannot substitute for parent bootstrap.

The image launcher records `ldd` after loading the image's saved runtime environment,
plus SHA-256 and canonical paths of MPI, cuSOLVERMp, NCCL, CUDA runtime and CUDA
compatibility libraries. GPU index, UUID, PCI address, model and driver version are
recorded inside that same container context. Science verifies these receipts and
rejects identity changes between the version probe and any calculation. This
preserves the existing system OpenMPI and public NVIDIA dependency selections.

## Reviewed MPI progress repair

All source adaptations retain an exact whole-file SHA-256 gate and a checked output
hash. The barrier drains MPI traffic after the NCCL ID broadcast and before blocking
NCCL initialization. In the shared-context layout it uses `ctx->comm` only on first
initialization, after the cached-context early return. No change is made to CAL or
the eigensolver/upload routines.

| Reviewed source layout | Original SHA-256 | Repaired SHA-256 |
| --- | --- | --- |
| v2026.2, three bootstrap sites | `379cda72ac8c18e18f30ffd019b37ae0e8216572c40f5e6ad2fbceb6decd4ad8` | `eb22082437dbee127fedd77a8f7e2f7cb05444b507b2a4be29843cc1fa9ceff3` |
| Shared context after #6465 | `9f68fe666f1f1c9da411c8bd6dd7810dd8572c39c486efbe4afb4a3c15e14b31` | `6fa681c45d5dce92eeb33a7047a851d5bcc5146133e4e50d48804a30f1fa7b40` |
| Assertion refactor #6611 | `8953ed28c2dc261c00e55e8d5a51ff9dc26050de28934ae54fc7f102a1386c23` | `8dd2ad5635cdbc4069b499c2fdc69e71eb7e8a012441345104bdedb2deccfaaf` |
| Upload optimization #6701, source `0fa5e2d5b4dc5c7a2e5f6923d56b90a78b8c54ea` | `a183434c133d66ac29632e24463af26cbbb40961d008c6480311a36c95a73980` | `c4825a9a3e81b68b821d141efbf9b61740e94e1136ed019ef3bd61dbd4721996` |

Upstream [#6701](https://github.com/cp2k/cp2k/pull/6701) changes complex generalized
lower-triangle input uploads and leaves `get_context()` unchanged; it does not
provide the MPI progress barrier. Its upload optimization is preserved byte for
byte. Known repaired files are accepted idempotently; unknown source bytes,
changed communicators and barriers inserted at another location require review.

Regression tests use frozen upstream files for all four layouts and reject missing
dispatch, incomplete/wrong NCCL ranks, changed libraries/GPU identity and numerical
regressions. Local tests establish controller behavior; SAI build and numerical
acceptance require real Slurm results, separately recorded for the tested main SHA.
