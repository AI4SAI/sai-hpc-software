# OpenMM 8.6.1 on SAI V100 nodes

The public module `openmm/8.6.1-auto` was verified on 11 December 2026.
It selects a native build for `4V100`, `16V100` or `8V100V0` from the Slurm
allocation. It runs the extracted installation directly. OpenMM is a manual
release, not a daily build target.

## Run inside a GPU allocation

Request one GPU with the appropriate project account and QoS. For this project,
use `rush-1o2gpu` on 4V100 and 8V100V0, or `flood-1o2gpu` on 16V100. The site
assigns CPUs from the GPU count. From a batch script or allocated shell:

```bash
source /etc/profile.d/lmod.sh
module load openmm/8.6.1-auto
export SLURM_EXPORT_ENV=ALL
srun --ntasks=1 --cpu-bind=cores openmm-python -m openmm.testInstallation
srun --ntasks=1 --cpu-bind=cores openmm-python simulation.py
module unload openmm/8.6.1-auto
```

The module provides `python`, `python3` and `openmm-python` through the same
wrapper. It disables user site-packages and defaults `OPENMM_CPU_THREADS` to one.
Select the allocated CUDA device explicitly in your simulation, for example:

```python
from openmm import Platform, app

simulation = app.Simulation(topology, system, integrator,
                            Platform.getPlatformByName("CUDA"),
                            {"Precision": "mixed", "DeviceIndex": "0"})
```

Device 0 is relative to the GPU visibility set by Slurm.

## Rebuild and qualify a candidate

This directory contains the recipe, installer and verification code. **The SIFs,
raw run evidence, frozen controller snapshots, generated selector, release
manifest and package checksums are separate administrator-package outputs.**
An ordinary Git checkout is not an installable bundle.

Use a frozen checkout on the SAI project filesystem and a new run ID. Prepare
the inputs once on a host with outbound access. Transfer the entire input
directory, including its bare Git repository, to a location readable by the
compute nodes if necessary. No network access is needed inside a build.

```bash
recipe=deployment/openmm-8.6.1
inputs=/absolute/path/to/new-inputs
run_id=openmm861-YYYYMMDD-r1
python3 "$recipe/fetch-inputs.py" "$inputs"
python3 "$recipe/build.py" submit --input "$inputs" --run-id "$run_id"
```

The submission uses the project account, minimal base SIF, pinned image driver
and one independent 8 GiB sparse overlay per target. Each compute node checks
the V100 NVRTC path by running a small kernel, then compiles the core, plugins
and Python extensions with GCC 13.3 and `-O3 -DNDEBUG -march=native -mtune=native`.
The recipe pins [OpenMM 8.6.1](https://github.com/openmm/openmm/tree/b399af4725573963b46d6c1083fdcf7a37615857)
by tag and commit and verifies the build-only Cython 3.0.12 wheel by SHA256.
It uses CMake 3.28.3, SWIG 4.2.0, Doxygen 1.9.8 and the site's setuptools/wheel.
The Python wheel is built against the new libraries in the overlay; the site
interpreter is never modified.

The runtime uses site CUDA 12.4.1 (NVRTC and cuFFT), Anaconda Python 3.12.7,
NumPy 1.26.4 and the system C++ runtime. CUDA 12.9.1 produced unsupported PTX
on driver 550.163.01. The Python wrapper preloads system `libstdc++.so.6` for
`GLIBCXX_3.4.32`, absent from the bundled Anaconda runtime. The package includes
the CPU/CUDA, AMOEBA, Drude and RPMD plugins, Python modules and extensions,
force fields, licenses and provenance. It excludes shared site dependencies,
build trees, tests, logs, development headers and Cython.

The 342 enabled upstream tests include 195 CUDA and 22 CPU tests. Only failures
explicitly marked stochastic by upstream can be retried automatically, twice
at most. All attempts are retained. An unmarked failure stops the build.
There is one separate, opt-in diagnosis for an intact failed 8V100V0 overlay:

```bash
python3 "$recipe/build.py" qualify-charge --run-id "$run_id"
```

Use this only for the sole `TestCpuConstantPotentialForce` failure at
`TestConstantPotentialForce.h:1107`. It requires the original source, target
and test signature, repeats three unchanged runs and three instrumented runs
(seeds 1, 2 and 20261210), then runs one formal CTest with only the initial
velocity seed fixed to 20261210. Assertions and tolerances remain unchanged.
The original test header and binary must be restored and installed libraries
must remain byte-identical. Other failures require investigation.

The build, read-only SIF, extracted files rebound at their exact compiled prefix
in the base SIF, and directly executed native export each run
`openmm.testInstallation` and [the numerical check](accept.py). The latter
uses a 2 nm PME water box with bundled `amber14/tip3pfb.xml` and compares CPU,
CUDA mixed and CUDA double with Reference. Limits are median relative force
below 1e-4, relative force RMS below 2e-4 and absolute energy error per atom
below 1e-4 kJ/mol. A 100-step, 1 fs CUDA mixed trajectory must move, stay finite
and show relative total energy drift below 0.005.

## Assemble, extract and recheck

After the three final jobs have exited successfully, use the same frozen
checkout to prepare a **new absolute path outside the repository** accessible
to the administrator. This checks Slurm accounting, test records, native export
receipts and SIF digests before assembling the handoff.

```bash
bundle=/absolute/path/to/new-administrator-package
python3 "$recipe/prepare.py" --run-id "$run_id" --destination "$bundle"
cd "$bundle"
sha256sum -c SHA256SUMS --quiet
bash install.sh --check
```

For a private trial, pass the same absolute staging root to all three commands.
The third submits one Slurm job per partition and mounts the trial files
read-only at their compiled paths using the minimal base SIF.

```bash
trial=/absolute/path/to/new-trial
bash install.sh --install --root "$trial"
bash install.sh --verify --root "$trial"
python3 accept-installed.py --root "$trial" --run-id "$run_id-trial"
```

Only the administrator installs public paths, from the prepared package:

```bash
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

The installer reads SIF data with the repository exporter (Apptainer SIF
metadata and `unsquashfs`), without running the image, compiling, or downloading
packages. It checks bytes, modes and links and preserves conflicting existing
files. It installs `/opt/apps/openmm/openmm-release-<build_id>/<PARTITION>`
and publishes `/opt/modules/modulefiles/apps/openmm/8.6.1-auto` last.
A different installed selector requires separate administrator review.

For a fresh post-install check, a project user runs
`python3 accept-installed.py --run-id "$run_id-public"` from the bundle. Check
the three resulting Slurm exit codes and each run's `results/accepted.json`,
`testInstallation.log`, `science.json` and `module-lifecycle.txt`. This also
checks module selection, load/unload, PATH restoration, plugin loading, Python
imports and library resolution. Use a unique ID for every new submission.

## Verified deployment record

The original build ID was `8.6.1-gb399af472557-r1eb0d5271815`. The initial
compilation jobs exited unsuccessfully **after** compilation at the Python
C++ runtime check. The intact builds were qualified after the wrapper repair;
the final SIFs used corrected manifest permissions. Those fixes are part of
the maintained build path here. The recipe digest includes the controller
snapshot, so rebuilding this checkout produces a new identity and requires
fresh qualification. The hashes below identify the original delivery only.

| Partition | Native target | Compile job | Final SIF/export | Private module | Public installation check |
| --- | --- | --- | --- | --- | --- |
| 4V100 | znver4 | 3533134 | 3535250 | 3536350 | 3553289 |
| 16V100 | znver3 | 3533135 | 3535641 | 3536351 | 3553290 |
| 8V100V0 | skylake-avx512 | 3534003 | 3535939 | 3536352 | 3553291 |

The final SIF/export, private module and public check jobs all completed with
exit code 0:0. The public checks verified the installed prefix and the
upstream Reference/CPU/CUDA force comparison. The additional 16V100 large-system
job 3554071 also completed (0:0). These records do not establish a speedup,
multi-GPU scaling, long-trajectory accuracy or coverage of the entire upstream
Python unit suite.

On 8V100V0, 341 unchanged upstream tests passed. The exact charge inequality
`charges1[i] != charges0[i]` failed once after unseeded velocities. Diagnostic
job 3535811 passed all six runs described above; the precise numerical trigger
was not reproduced. The last test passed in 3535939 with the fixed seed only.
It was not an upstream-marked stochastic retry or a change to delivered code.

| Partition | Original administrator SIF SHA256 |
| --- | --- |
| 4V100 | `880905d174db3fd2a2c7c9e53010a2ba8dff63acd43394d307822cb201b7fba3` |
| 16V100 | `8729bb4985d9273b9be4fea6ed36db51e1c6112434217cf506d98017d98d729a` |
| 8V100V0 | `9c8bb8d76f1668756f0a609d662751db88bd4e22d47431a11bb7f74c7c05b7c6` |
