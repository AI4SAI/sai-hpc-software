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

Status (2026-12-15): DSPRHBM, 4V100 and 8V100V0 builds and native export
readback passed. V100 host/device PBE, LDA and HSE comparisons passed on 4V100
and 8V100V0. DSPRHBM and 4V100 existing scientific acceptance passed; 8V100V0
multinode recovery and the queued 16V100 build remain pending.

`install.sh`, `install.py` and `3.11.0-beta15-auto` are administrator package
templates. Eleven installer integrity tests passed, but no accepted four-partition
`release.json` or `runtime-plan.json` has been produced and the private installation
rehearsal is pending. These files alone are not an installable release. The installer
refuses to proceed without the pinned manifests, scientific proofs and images.
It preserves different existing files instead of overwriting them. The final module
loads Libxc before CUDA 12.9.1 so that Libxc's CUDA 12.4 runtime path cannot take
precedence over the application's newer CUDA runtime.
