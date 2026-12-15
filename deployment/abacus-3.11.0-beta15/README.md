# ABACUS beta15 with public Libxc 7.2.1

Source: `deepmodeling/abacus-develop`, tag `v3.11.0-beta15`, commit
`e592db8e9651bd2eb69a571c3cc9728418f03267`.

This candidate retains the SAI ABACUS build and scientific acceptance pipeline,
using the existing public Libxc 7.2.1 layout without modifying that installation.
DSPRHBM links `cpu-gnu13`; the V100 targets link their own `cuda-gnu13` libraries
with `ENABLE_LIBXC_CUDA=ON`. CMake discovery, runtime library resolution,
module hashes and the Libxc DSO hash are recorded and checked. Existing SAI
MPI, CUDA 12.9.1, ELPA and optional-feature configuration are retained.

Builds run in private SIF overlays at their final versioned application prefixes.
No public application or module is written by this task. The administrator
installation package is produced only after scientific and native qualification.

Inside an allocation, using a frozen copy of this repository:

```bash
export SAI_SOFTWARE_ROOT=/org/org-open-sai/proj-sai-hpc-software
python3 controller/software_controller.py submit abacus UNIQUE_RUN_ID \
  e592db8e9651bd2eb69a571c3cc9728418f03267 v3.11.0-beta15 4v100-avx512 \
  --track release --source-ref v3.11.0-beta15 --jobs 6 --minutes 240 --overlay-mb 32768
```

The controller submits the actual build allocation. Inspect `job.id` and the
queue before continuing an interrupted submission; never submit a second copy.
Supported candidate targets: DSPRHBM, 4V100, 16V100 and 8V100V0. The current
ABACUS ELPA selector does not support A100; Libxc availability alone is not
ABACUS A100 qualification.

Acceptance must include the existing PW, HSE, DeePKS and distributed GPU
checks, plus same-binary `device_xc cpu/gpu` comparisons using explicit Libxc
functionals and evidence of device-pointer evaluation. `device gpu` alone
does not enable Libxc GPU evaluation. Beta15 defaults `device_xc` to `cpu`;
the GPU option covers LDA/GGA potentials and the semilocal HSE contribution.
Meta-GGA, response kernels and separate force/stress evaluations retain CPU
paths. Libxc OFR2 boundary diagnostics do not block this preinstallation.


All four partitions passed compilation, scientific qualification, native export and private installation acceptance. A100 remains unqualified.

[REPORT.en.md](REPORT.en.md)

The complete package includes pinned images, evidence, release.json and runtime-plan.json. The source installer alone is insufficient. prepare-release.py accepts an explicit partition subset and accounts for pending partitions. prepare-native-reference.py, private-rehearsal.py and verify-rehearsal.py reproduce private native qualification without writing public /opt.

To extend a package without rerunning unchanged partitions, use `private-rehearsal.py submit --partitions 16V100`, then `verify-rehearsal.py --inherit-package PATH_TO_FROZEN_THREE_PARTITION_PACKAGE`. The verifier rereads the original results and rejects changed images, scientific evidence, runtime inventories, modules, references or installers. Inherited results are explicitly marked.
