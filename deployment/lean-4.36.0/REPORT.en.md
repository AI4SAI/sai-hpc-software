# Lean/Lake 4.36.0 + Mathlib: DSPRHBM delivery report

2026-12-16, China Standard Time. DSPRHBM qualification is complete. Public /opt installation is left to the administrator; no public installation was performed and saiuser01 was not used.

## Delivery paths

Complete package: `/home/stardust/lean-4.36.0-DSPRHBM-admin`.
SIF: `/home/stardust/lean-4.36.0-DSPRHBM-admin/lean-4.36.0-mathlib-DSPRHBM.sif`.
Installer: `/home/stardust/lean-4.36.0-DSPRHBM-admin/install.sh`.
The package is an actual file copy. The original remains at `/org/org-open-sai/proj-sai-hpc-software/runs/lean436-dsprhbm-r2/administrator`.

## Qualification evidence

- r1 job 3673474: d9470n02, COMPLETED 0:0, elapsed 01:20:38. Its original permissions are unsuitable for sharing; r1 is not a delivery artifact.
- r2 job 3675009: d9470n01, COMPLETED 0:0, elapsed 00:52:09, frozen recipe 2973183c.
- r2 normalized shared permissions: all users can read/traverse, with no group/other writes. The per-file content inventory is identical before and after normalization.
- Valid proofs passed and an invalid proof was rejected. A Lake native executable and Mathlib ring/linarith/norm_num examples passed. The repackaged read-only offline SIF and native export passed; overlay evidence is inherited from r1.
- Private administrator installation, module load/unload, repeat installation and conflict rejection passed; see `evidence/admin-accepted.json`, `evidence/admin-module.log` and `evidence/sacct.txt`.
- SIF SHA256: `7d453c04028f55e413fe3b3ad9f05ede88960c65a1f5b93475aac008cae3f4e0`.
- Content inventory SHA256: `165bc35d458c1b8e45aa4316ab4d4a93229ba6e56bae0d14de2da4712043ffde`.
- release.json SHA256: `22c61153b5978faa061f0a4f4c4b33ec4fd6d3045c93e78667eed6267d7b2255`.

## Administrator installation

An administrator with permission to write the public directories should run these commands. The installer checks existing files and refuses conflicting content.

```bash
cd /home/stardust/lean-4.36.0-DSPRHBM-admin
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

Installation prefix: `/opt/apps/lean/4.36.0/DSPRHBM`.
Module file: `/opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm`.
Required tools: Python 3.11 or newer, unsquashfs and `/opt/devtools/apptainer/1.4.4/bin/apptainer`.

## Usage and scope

Load the module inside a DSPRHBM Slurm allocation; thread counts must not exceed allocated CPUs. The module sets PATH and LEAN_ROOT. Create the project in a writable working directory:

```bash
module load lean/4.36.0-dsprhbm
lean --version
lake --version
lean-mathlib-new "$PWD/my-lean-project"
cd my-lean-project
lake build
```

The environment uses official portable x86_64 Lean binaries and fixed Mathlib 4.36.0 dependencies/caches, without CUDA or MPI dependencies. This establishes functionality on DSPRHBM, not native ISA recompilation or measured HBM acceleration. Mathlib caches are reused; this is not a full source proof recheck of Mathlib. The final-directory copy/check receipt is recorded separately in delivery-receipt.json.
