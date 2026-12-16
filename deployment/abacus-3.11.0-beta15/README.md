# ABACUS beta15 with public Libxc 7.2.1

Source: `deepmodeling/abacus-develop`, tag `v3.11.0-beta15`, commit
`e592db8e9651bd2eb69a571c3cc9728418f03267`.

This deployment retains the SAI ABACUS build and scientific acceptance pipeline,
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
  --track release --source-ref v3.11.0-beta15 --deployment abacus-beta15-libxc721 \
  --jobs 6 --minutes 240 --overlay-mb 32768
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

## Explicit selection and frozen qualification

`--deployment abacus-beta15-libxc721` is required for a new build with the
qualified Libxc 7.2.1 dependency. The controller accepts it only for the exact
source/tag/version above on the four qualified CPU/V100 targets. It records the
selection in the canonical identity and submission receipt, gives it a distinct
installation/artifact path, and carries it through repacking, feature checks,
runtime inventories, module generation and XC qualification. The shell build
checks the loaded Libxc root against that selection; installed module availability
never chooses the policy. Use the same flag with `identity` and `lookup`.

Omitting the flag retains Libxc `7.0.0-auto`, including generic beta15 builds,
ABACUS daily routes and other software's current environment policy. Default
build options do not acquire `ENABLE_LIBXC_CUDA` or the pinned `Libxc_DIR`.
The selected CPU build explicitly disables Libxc CUDA; selected V100 builds
explicitly enable it. No application physics default is changed: beta15 still
defaults `device_xc` to `cpu`. Generated modules load Libxc before CUDA 12.9.1,
so Libxc's CUDA 12.4.1 library path does not take precedence.

The dated reports describe the **existing frozen** four-partition package with
recipe fingerprint `0c1edb01046cc5ff9c87644db50f7f742b315d2dc2dd06dee64e34b34c113b60`.
Its original identities predate the explicit selector. XC tools recognize that
exact source/recipe as historical evidence; they reject unselected new recipes.
The fixed administrator installer and module remain pinned to those qualified
images and their original prefix. The integrated source has a new recipe identity;
a future rebuild requires fresh qualification and its own installer/module at its
new prefix. Local/CI tests of this integration do not qualify a new SIF.

## Installed layout and administrator extraction

The full module text is [3.11.0-beta15-auto](3.11.0-beta15-auto). It is installed
at `/opt/modules/modulefiles/apps/abacus/3.11.0-beta15-auto`.

```text
/opt/apps/abacus/abacus-release-v3.11.0-beta15-ge592db8e9651-r0c1edb01046c/
  {DSPRHBM,4V100,16V100,8V100V0}/
    bin/abacus
    dependencies/nep/lib/libnep_cpu.so
    dependencies/libtorch/lib/
    # Remaining runtime libraries/data are enumerated in runtime-plan.json.
/opt/modules/modulefiles/apps/abacus/3.11.0-beta15-auto
```

The accepted home copy is `/home/stardust/abacus-beta15-libxc721-admin-four-r1`;
the original project package remains frozen at the path in the dated report.
An administrator with permission to write the final destinations runs:

```bash
cd /home/stardust/abacus-beta15-libxc721-admin-four-r1
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

Keep the **whole** package: `images/*.sif`, `evidence/`, `release.json`,
`runtime-plan.json`, `native-reference.json`, private acceptance records,
the module, `install.py`, `install.sh` and `SHA256SUMS`. Tools required by the
installer are Python 3.11 or newer, `unsquashfs` and
`/opt/devtools/apptainer/1.4.4/bin/apptainer`. It verifies the pinned SIF and
inventories, extracts the listed runtime files with `unsquashfs -offset`, checks
the extracted bytes, and publishes the module last. Image programs are not run
by the extraction step. Existing different content is refused; an identical
installation is reusable. Development headers and workflow evidence stay in
the package. All external dependencies named in the complete module must remain
installed at their recorded paths, including the per-partition Libxc 7.2.1.

Inside a matching Slurm allocation:

```bash
source /etc/profile.d/lmod.sh
module use /opt/modules/modulefiles/apps
module load abacus/3.11.0-beta15-auto
abacus --info
mpirun -np "$SLURM_NTASKS" abacus
module unload abacus/3.11.0-beta15-auto
```

Use calculation inputs and MPI resources appropriate for that allocation.
A100, a new recipe build, and the current public installation are outside the
historical qualification claim. See the dated report for retained failed attempts,
recovery evidence, numerical limits, and inherited private acceptance.
