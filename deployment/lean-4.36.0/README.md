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
