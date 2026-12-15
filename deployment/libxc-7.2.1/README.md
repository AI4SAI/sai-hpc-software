# Libxc 7.2.1: SIF builds and manual native preinstallation

Qualification is in progress; see [current evidence and remaining work](STATUS.md).

The owner-approved deployment scope is successful builds, upstream tests, C/C++/GNU/NVHPC
Fortran interfaces, real CUDA calls, and numerical checks for LDA, PBE, HSE06, LC-wPBE,
SCAN and TPSS. `check_grid.py --suite common` applies these gates with the original
tolerances and available derivative orders. HSE06 here covers the Libxc contribution,
not full exact exchange or an end-to-end ABACUS HSE calculation.

The synthetic low-density, zero-gradient OFR2 high-derivative grid is an additional
diagnostic and does not block general deployment. `--suite ofr2-diagnostic` can still
reproduce the issue and return failure independently; original arrays and high-precision
diagnostics are retained. No upstream functional changes, common-suite tolerance changes
or OFR2 repair are required. OFR2 remains available in the library.

This recipe builds Libxc **inside a managed file-backed overlay**, on the actual
SAI compute partition, at its final path:

`/opt/devtools/libxc/7.2.1/<PARTITION>/{cpu,cuda}-gnu13`

The result is an immutable SIF. An administrator subsequently copies the exact
installation directory out of that SIF. A source recipe or a passing container
build alone does not establish that the public installation has been completed.

## Configuration and coverage

- Official tag 7.2.1, commit and archive SHA256 pinned in `lock.json`.
- GCC/GFortran 13.3.0, CUDA 12.4.1, separate NVHPC 26.3 Fortran wrapper.
- C/C++ C API, GNU Fortran modules, independent NVHPC Fortran modules.
- Shared CPU and CUDA libraries, `MAXORDER=4`; individual functional capabilities
  still determine which derivatives are available.
- CUDA native device images for **SM70 and SM80**, covering V100 and A100.
- `-O3 -march=native -mtune=native` evaluated on each compute node; floating-point
  contraction stays disabled and fast-math is not enabled.
- Targets: DSPRHBM and the five V100/A100 partitions. **Only partitions in an
  accepted `release.json` are qualified.** A queued partition is not coverage.

Compiler-generated Fortran `.mod` files are not portable between GNU and NVHPC.
GNU applications link `Libxc::xcf03` or `lib/libxcf03.so`; NVHPC applications use
`fortran/nvhpc26.3/include` and `fortran/nvhpc26.3/lib/libxcf03.so`, together with
the same `lib/libxc.so`. Other Fortran compilers are not yet qualified.

## Reproduce

Use a frozen checkout of this repository on SAI. On the login/controller host,
download the source URL in `lock.json` and verify its SHA256. Prepare a private
Python 3.12 test environment using `test-requirements.txt`; the environment is
used only for acceptance, not as a runtime dependency of the installed C library.
Keep the environment and source immutable during the run. No downloads take
place in the build container, whose network is disabled.

```bash
python3 deployment/libxc-7.2.1/build.py submit \
  --run-id libxc721-sif-YYYYMMDD-r1 --partition 4V100 \
  --input /absolute/source-cache --test-env /absolute/private-test-env
```

Repeat for each desired partition using a new run ID. GPU jobs request one GPU;
the site supplies its CPU/memory resources. CPU jobs request eight CPUs and 16 GiB.
CPU jobs use three compiler processes; GPU jobs use one to bound peak memory
during fourth-derivative CUDA compilation. Source, build tree, install tree and
SquashFS creation stay in the overlay; only results and final image bytes leave it.
Host dependencies are bound read-only at specific compiler/CUDA directories.
In particular, `/opt/devtools` is **not** bound over the image installation.

The recipe reuses `controller/cp2k_image_driver.py`, the pinned managed overlay
driver, `remote_controller.container_command`, and `create_rootfs.sh`.
Every submission records recipe-file hashes, source/base image identity and test
package versions. Changing a recipe after submission is rejected. Preserve the
submitted checkout or use another checkout for later revisions.

## Acceptance

Each build runs upstream CTest with unchanged assertions, then checks installed
CMake C/C++/Fortran consumers, GNU and NVHPC Fortran, and CPU/GPU functional values
and derivatives. The grid covers LDA, PBE, HSE06, LC-wPBE, SCAN and TPSS,
polarized/unpolarized densities, exact spin ties, and small gradients/densities.
CUDA evaluation uses actual device arrays. Fortran GPU tests check allocation,
copy status and analytic LDA results. The same checks run against the final SIF
and directly against a private extracted native directory. The exported file
inventory must match the compiled installation byte for byte.

Passing these checks does not establish ABACUS end-to-end acceptance, multi-GPU
performance, or correctness for every possible scientific input. Failed phases
and their overlays are retained. A failed test blocks release preparation.

If an image was created but its runtime qualification failed, fix the verifier
in a new frozen checkout and reuse the checksummed image. Inside a Slurm
allocation with the same partition and native CPU model, run:

```bash
python3 deployment/libxc-7.2.1/build.py qualify /absolute/original-run
```

This requires completed build acceptance and a terminated original job. It reruns
both SIF and exported-native checks, preserves earlier failures, and records the
new recipe hashes and qualification job. NVHPC configuration is generated in
private scratch and selected with `NVLOCALRC`, so no writable home is required.

## Incremental CUDA compilation

If a CUDA build reaches its time limit after CPU tests passed, run
`build.py resume <original-run> --run-id <new-id> --jobs 6` in a new Slurm allocation
on the same partition and CPU model. The original job must have stopped. This copies
its overlay and receipts, validates the cached source/compiler/configuration, retains
the CPU installation and existing CUDA object files, then completes CUDA compilation,
upstream tests and all three qualification routes. It refuses an already qualified run.
For six compiler processes, the current 8V100V0 allocation uses two GPUs, 12 CPU cores
and approximately 92 GiB of memory. GPUs supply the allocation and subsequent tests;
the compilation itself runs on CPUs. Do not change a recipe used by a running job.

## Administrator delivery

If the build and upstream CTest completed but later qualification failed, run
`build.py recover <original-run> --run-id <new-unique-id>` inside a Slurm allocation
on the same partition and CPU model. It refuses active builds and failed/skipped upstream
tests, copies the original overlay, then verifies, packs and tests the export. Original
images, logs and failures are retained. This path neither recompiles Libxc nor bypasses
the current qualification gates.

After the jobs finish successfully:

```bash
python3 deployment/libxc-7.2.1/prepare.py \
  --run /org/org-open-sai/proj-sai-hpc-software/runs/<run-id>-4V100 \
  --run /org/org-open-sai/proj-sai-hpc-software/runs/<run-id>-16V100 \
  --output /absolute/new/administrator-bundle
```

Include only fully accepted builds. To apply the owner's approved M80 reuse,
include the accepted M40 run and pass `--reuse-m80`. The manifest then records
`partition_links: {"8A100M80": "8A100M40"}` separately from the tested entries.
The installer creates the relative directory symlink `8A100M80 -> 8A100M40`.
Modules use the partition name directly and retain the exact CPU-model guard. This does not claim an independent M80 build or Libxc test. Historical
job 3618932 recorded the same Threadripper PRO 5975WX CPU as the M40 build.

The bundle contains `release.json`,
checksums, evidence and the extraction script. Keep the referenced SIFs available.
The administrator reviews the recorded paths and runs:

```bash
cd /absolute/administrator-bundle
sha256sum -c SHA256SUMS
python3 export.py                 # check only
python3 export.py --install       # manual copy to /opt, then versioned modules
```

For a private rehearsal, pass `--install --root /absolute/private-trial`. The
module files retain their final `/opt` paths. No program from the SIF is executed
by the administrator script; it uses SIF metadata and `unsquashfs`, verifies file
hashes and relative links, refuses different existing contents, and publishes
modules last. It does not change defaults or remove older Libxc versions.

Versioned modules are `libxc/7.2.1-cpu-auto` and, when GPU partitions are accepted,
`libxc/7.2.1-cuda-auto`. They select the partition and reject a CPU model different
from the qualified native build. CUDA clients must explicitly choose
`XC_FLAGS_ON_HOST` or `XC_FLAGS_ON_DEVICE` with matching buffers. Applications
without this initialization should use the CPU module.

After administrator installation, rerun `verify.sh` on allocated nodes against
the public prefix and check module load/unload before announcing availability.
Public installation is a separate step; this recipe never logs in as saiuser01.

For a fresh GPU build with additional compiler resources, pass `--gpus 2 --jobs 6` to `build.py submit`. SAI assigns 12 CPU cores and 92 GiB for this two-GPU allocation; the compiler limit remains bounded to control memory use. Use `--exclude <node>` for a known unhealthy node. Do not resume a filesystem with corruption: preserve its evidence and submit a fresh run from the pinned archive.

The export selects only cpu-gnu13 on DSPRHBM and only cuda-gnu13 on GPU partitions. Both Fortran interfaces remain in each selected backend. The original SIFs retain the reference CPU build, but it is not installed on GPU partitions. For private CUDA-only acceptance, verify.sh accepts an optional fifth argument pointing to an already qualified CPU reference prefix; that reference is test-only.
