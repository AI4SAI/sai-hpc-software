# CUDA driver compatibility guard for site Tcl modulefiles

This administrator package installs a managed Tcl compatibility guard block into
site CUDA modulefiles under `/opt/modules/modulefiles/devtools/cuda` (or a custom
`--module-dir`).

## Why this exists

On GPU nodes running an older NVIDIA host kernel driver branch (for example `R550`,
whose native CUDA Driver API ceiling is **CUDA 12.4 / PTX ISA 8.4**), loading a newer
CUDA toolkit module such as `cuda/12.6.3` (minimum native Linux driver `560.35.05`,
PTX ISA `8.5`) without active forward-compatibility libraries (`libcuda.so.1` and
`libnvidia-ptxjitcompiler.so.1`) creates a silent failure mode:

- Precompiled SASS libraries such as `cuBLAS` still succeed via CUDA 12 minor-version compatibility.
- Runtime PTX JIT paths such as `NVRTC` emit PTX `8.5` and fail mid-job with `CUDA_ERROR_UNSUPPORTED_PTX_VERSION`.

## Behavior

The managed Tcl block (`# BEGIN SAI CUDA DRIVER GUARD` / `# END SAI CUDA DRIVER GUARD`)
runs **only** on `module load`:

1. Reads the node's running NVIDIA kernel driver version directly from
   `/sys/module/nvidia/version` (falling back to `/proc/driver/nvidia/version`) with no
   subprocesses and no GPU wake-up.
2. Does nothing on `module show`, `help`, `whatis`, `avail`, `unload`, Lmod system cache
   refresh, or CPU-only/login nodes where no NVIDIA kernel driver is loaded.
3. Passes silently on nodes whose driver meets the module's exact NVIDIA Linux x86_64
   minimum driver requirement (for example `560.35.05+`, `570+`, `580+`, or `590+` on
   newer GPU nodes).
4. On incompatible drivers, dynamically finds the highest compatible installed `cuda/<ver>`
   module in the same directory using the exact same per-release threshold table (following
   symlink aliases to their real target versions), blocks the load by default
   (`policy=block`), and prints the compatible `module load` command.
5. Preserves an explicit user escape hatch for intentional SASS-only minor-version
   compatibility or offline compilation: `SAI_CUDA_DRIVER_CHECK=warn` (prints the warning
   and proceeds) or `SAI_CUDA_DRIVER_CHECK=off` (skips the check). If a loaded session
   later runs `module refresh` in a subshell, export the variable (`export SAI_CUDA_DRIVER_CHECK=warn`)
   so the override remains active across subshells.

Protected app-runtime versions (currently `cuda/12.9.1`) are deferred during default
auto-discovery—including when referenced through symlink aliases such as `12.9 -> 12.9.1`—so
preinstalled applications relying on precompiled SASS or explicit forward-compatibility
paths continue loading uninterrupted. Pass `--version 12.9.1` explicitly (defaulting to
`policy=warn`) only if you want a non-blocking warning on direct `cuda/12.9.1` loads.

## Built-in NVIDIA Linux x86_64 minimum driver table

Derived from NVIDIA CUDA Toolkit Release Notes (Table 3, Linux x86_64). Two-part module
names (such as `12.4`) map to their GA release (`12.4.0`). Unknown update versions fail
closed unless `--min-driver` is supplied explicitly.

| CUDA release | Minimum Linux driver | PTX ISA |
| --- | --- | --- |
| `11.8` (`11.8.0`) | `520.61.05` | `7.8` |
| `12.0` / `12.0.1` | `525.60.13` / `525.85.12` | `8.0` |
| `12.1` / `12.1.1` | `530.30.02` / `530.30.02` | `8.1` |
| `12.2` / `12.2.1` / `12.2.2` | `535.54.03` / `535.86.09` / `535.104.05` | `8.2` |
| `12.3` / `12.3.1`–`12.3.2` | `545.23.06` / `545.23.08` | `8.3` |
| `12.4` / `12.4.1` | `550.54.14` / `550.54.15` | `8.4` |
| `12.5` / `12.5.1` | `555.42.02` / `555.42.06` | `8.5` |
| `12.6` / `12.6.1`–`12.6.2` / `12.6.3` | `560.28.03` / `560.35.03` / `560.35.05` | `8.5` |
| `12.8` / `12.8.1` / `12.8.2` | `570.26` / `570.124.06` / `570.211.01` | `8.7` |
| `12.9` / `12.9.1`–`12.9.2` | `575.51.03` / `575.57.08` | `8.8` |
| `13.0` (`13.0.0`) | `580.65.06` | `9.0` |
| `13.1` (`13.1.0`) | `590.44.01` | `9.1` |

## Usage

Default operation is read-only (`--check`). Backups must reside outside the module
directory (default `~/sai-hpc-module-backups/cuda-driver-guard/<timestamp>`) so no
backup files appear in `module avail`. Existing module symlinks, file permissions, and
group ownership (within the caller's groups when non-root, or full `uid:gid` when root)
are preserved across both `--install` and `--remove`.

```bash
# Read-only preflight across /opt/modules/modulefiles/devtools/cuda
bash deployment/cuda-driver-guard/install.sh --check

# Guard only cuda/12.6.3 (read-only check, install, verify)
bash deployment/cuda-driver-guard/install.sh --check --version 12.6.3
bash deployment/cuda-driver-guard/install.sh --install --version 12.6.3
bash deployment/cuda-driver-guard/install.sh --verify --version 12.6.3

# Clean rollback (restores original modulefile byte-for-byte with original mode/group)
bash deployment/cuda-driver-guard/install.sh --remove --version 12.6.3
```

The managed block runs only on `module load` and does not change `module-whatis`,
`ModulesHelp`, or module paths, so no Lmod spider cache format change is required.
