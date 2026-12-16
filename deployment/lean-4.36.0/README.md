# Lean 4.36.0 + Mathlib on SAI DSPRHBM

This recipe assembles official portable x86_64 Lean/Lake 4.36.0 binaries and pinned Mathlib 4.36.0 with its offline cache inside a private SIF. It is DSPRHBM qualification, not a native ISA rebuild or a measured HBM speedup. No CUDA or MPI is required. Public installation is performed only by the administrator.

Final prefix: `/opt/apps/lean/4.36.0/DSPRHBM`.
Module: `/opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm`.

## Reproduce

1. Run `python3 prepare-inputs.py WORK` on a connected workstation to verify the official Lean SHA-256, pin Mathlib/dependencies and fetch its cache. Use a fresh work directory for a new preparation.
2. Transfer `WORK/inputs` and an immutable checkout containing this directory and `controller` into the private SAI project tree.
3. Run `python3 -B deployment/lean-4.36.0/build.py submit --input INPUTS --run-id UNIQUE_ID`. Allocation: DSPRHBM, rush-cpu, 8 CPU cores, 32 GiB, 120 minutes. Before retrying any uncertain submission, inspect its existing receipt and Slurm state.
4. The job assembles at the final prefix, checks proofs/Lake compilation, packs a SIF, repeats tests in the read-only SIF with container networking disabled, checks exported content and native use, then rehearses the admin installer privately, including module load/unload, idempotency and conflict rejection.
5. Deliver only after `admin-rehearsal/accepted.json` confirms success. `results/completed.json` covers SIF/export qualification only.

The original Mathlib manifest stays unchanged. `lean-mathlib-new DIRECTORY` creates a writable project with path dependencies on the fixed installation. User sources and build outputs stay in the new project. Do not run `lake update` or `lake exe cache get` in the shared installation; use a user-owned environment to change dependencies.

## Install and use

The complete generated `administrator` directory, including SIF and manifests, is required. The installer template alone is not an installable release.

```bash
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

Different existing files are rejected. `--private-root DIR` redirects extraction for rehearsal; its module retains the production prefix, so rehearsal uses a separate module copy with only that path substituted.

Inside a DSPRHBM allocation:

```bash
module load lean/4.36.0-dsprhbm
lean --version
lean-mathlib-new "$PWD/my-proofs"
cd my-proofs
lake build
lake env lean -j4 Proofs.lean
```

Keep Lean threads and Lake concurrency within the allocated CPUs. Tests cover correct/incorrect proofs, evaluation, a native executable, and Mathlib ring/linarith/norm_num. They do not measure scaling or HBM performance, or recheck the whole Mathlib library from source.

## Shared permissions

The installation must be readable/traversable by all users, with no group/other writes. This is checked in SIF, native and installer routes. To finalize the original private-permission qualification without modifying its frozen recipe, use `python3 -B deployment/lean-4.36.0/finalize-permissions.py submit --source SOURCE_RUN --run-id NEW_RUN` only after its Slurm job completes successfully. This preserves and checks the source image and payload, changes access modes only, then repeats read-only SIF, native and private administrator acceptance. The final record explicitly retains the original overlay qualification.

## Completed delivery and installation reference

DSPRHBM qualification is complete. The [dated delivery report](REPORT.en.md)
records the permission-corrected r2 SIF, successful job 3675009 and private
administrator/module acceptance. The original r1 and its evidence remain preserved.
These are historical cluster results; repository/CI tests do not constitute a new
Lean build or public installation.

The installed layout is:

```text
/opt/apps/lean/4.36.0/DSPRHBM/
  bin/                         # official Lean/Lake tools and lean-mathlib-new
  include/                     # official portable toolchain headers
  lib/                         # official toolchain libraries
  src/                         # bundled toolchain sources
  share/mathlib/
    Mathlib.lean
    Mathlib/
    lake-manifest.json         # original pinned upstream lock
    .lake/build/              # offline compiled cache
    .lake/packages/           # fixed dependency sources and caches
  share/sai/inputs.json        # pinned input provenance
/opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm
```

The complete module contents are in [4.36.0-dsprhbm](4.36.0-dsprhbm). It adds the
fixed toolchain to PATH and sets LEAN_ROOT inside DSPRHBM allocations. It has no
CUDA or MPI dependency and does not modify a default module.

Exact administrator verification and SIF extraction commands:

```bash
cd /home/stardust/lean-4.36.0-DSPRHBM-admin
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

Required inputs are the complete accepted administrator directory: the
`lean-4.36.0-mathlib-DSPRHBM.sif`, `release.json`, `payload.json`,
`completed.json`, `cpu.json`, module file, `install.py`, `install.sh`,
`inventory.py`, `verify.sh`, checksums and acceptance evidence. Required tools
are Python 3.11 or newer, `unsquashfs` and
`/opt/devtools/apptainer/1.4.4/bin/apptainer`. The installer reads the SIF table,
extracts the exact prefix using `unsquashfs -offset`, verifies its content and
shared permissions, then publishes the module. It never executes the image's
Lean programs during extraction. All users must be able to read/traverse the
installation, and group/other writes are rejected. Different existing files or
modules and symlinked destination ancestors are refused.

For **new** assemblies, `prepare-inputs.py` requires the official
`lean-4.36.0-linux.tar.zst` (SHA-256
`2b7ab1ed8b92d2e6abfaf41344823b510064dbc9c0260cac73eb496ab2dea6eb`),
Mathlib commit `fc4f59e577feb1a4956671bc04ac18aaaf8cd842`, all dependencies
pinned by its unchanged manifest and the offline cache. It produces
`mathlib-4.36.0-offline.tar.zst`, `provenance.json` and `SHA256SUMS` alongside
the official Lean archive. Those assembly inputs are distinct from the accepted
administrator package above. Binaries, payloads and private logs stay outside Git.
