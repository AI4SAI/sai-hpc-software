# GPU4PySCF 1.9.1 for SAI

This is a rebuild recipe, not an installable bundle. The SIF, native file
inventory, release lock, scheduler records and science receipts are generated
outside the checkout. The same native tree serves V100 and A100; no Apptainer
runtime or personal Python environment is needed after extraction.

## Use the installed module

In a fresh single-GPU Slurm allocation:

```bash
module load gpu4pyscf/1.9.1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
gpu4pyscf-python "$GPU4PYSCF_ROOT/share/sai/water.py"
module unload gpu4pyscf/1.9.1
```

Replace the sample path with your script. Ordinary Python is unchanged.
The launcher uses the interpreter and standard library from
`/opt/apps/conda_env/byteqc/main/bin/python3.11` with site packages disabled,
the extracted packages and `/opt/devtools/nvidia/cuda-12.6.3`. It overrides the
child's search paths and PySCF configuration; no CUDA module is needed.

## Rebuild in a fresh private directory

Use the [official v1.9.1 source](https://github.com/pyscf/gpu4pyscf/tree/816ed50187c30934073d601dea1b546cd6d6d27c),
not a later checkout reporting the same version. The release's setup allows
GPU4PySCF Libxc >= 0.8.1. The locked 0.9.0 wheel matches its wheel builder
and contains CUDA Libxc 7.1.2. See NOTICE and retain the packaged licenses.
Use Python 3.11+ for the tools. Start at the repository root with a new,
shared, writable path in `RUN` outside Git. Use the site project allocation
for compilation, packaging, trials and evidence verification.

```bash
umask 077
mkdir "${RUN:?set an unused absolute run path}"
cp -r deployment/gpu4pyscf-1.9.1 "$RUN/recipe"
cd "$RUN"
mkdir logs work
python3 recipe/fetch.py inputs
sbatch recipe/build.sbatch
# After a successful build, set BUILD to its job ID:
sbatch recipe/pack.sbatch "$BUILD"
# Only after packaging succeeds:
sbatch recipe/trial.sbatch
```

The builder verifies the site minimal-v1 SIF and uses Apptainer 1.4.4 with
read-only toolchain binds. CMake builds upstream sources once with solvent,
no optional CUTLASS, external Libxc, generic x86-64 host flags and
`70-real;80-real`. Packaging checks the actual compiler commands, ELF
dependencies and cuobjdump listings. All 12 new GPU libraries need both
architectures and no PTX; Libxc and cuTENSOR must also contain both.
Keep `work/$BUILD` and `work/$PACK` for audit (including compile_commands.json,
cuda.json and the original SIF). Each new pack creates **admin/** with its
own SIF offset, file manifest, module hashes and empty acceptance map.
Never reuse a previous qualification. Use a new run directory for a rebuild.

After a successful trial (fresh extraction, verification and repeat install),
submit one `recipe/science.sbatch` per partition from the run directory.
Use `sbatch -p 16V100 -q flood-1o2gpu recipe/science.sbatch`; use
`rush-1o2gpu` on 4V100, 8V100V0, 8A100M40 and 8A100M80. Each job verifies
the same trial tree before loading the module. Check the job logs and wait
for all five to complete. With BUILD, PACK, TRIAL and the five successful
job IDs set, assemble the evidence and qualify in the run directory:

```bash
set -euo pipefail
jobs=("$V4" "$V16" "$V8" "$A40" "$A80")
mkdir -p admin/evidence/logs
for id in "${jobs[@]}"; do
    cp "logs/result-$id.json" "logs/water-$id.log" admin/evidence/logs/
done
sacct -X -P -j "$BUILD,$PACK,$TRIAL,$V4,$V16,$V8,$A40,$A80" \
    -o JobID,Account,Partition,State,ExitCode,NodeList,AllocTRES > admin/evidence/sacct.psv
python3 -B admin/qualify.py admin --record "$TRIAL" "${jobs[@]}"
(cd admin && find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > SHA256SUMS)
```

Send the administrator a readable copy of that directory through site
channels together with an independently verified digest of SHA256SUMS.
Keep receipts and raw logs out of Git.

## Administrator extraction

Run only inside a trusted complete handoff, stopping on any error:

```bash
set -e
sha256sum -c --quiet SHA256SUMS
/usr/bin/python3 -B qualify.py .
bash install.sh check
bash install.sh install
bash install.sh verify
```

Only install writes the versioned prefix `/opt/apps/gpu4pyscf/1.9.1` and
`/opt/modules/modulefiles/apps/gpu4pyscf/1.9.1.lua` (and missing parents).
It uses unsquashfs at the recorded offset, verifies the inventory before
placement and refuses conflicting files or symlinks. Check the public
module and permissions as an ordinary user after installation.

## Qualification scope (2026-12-14)

The original SIF SHA-256 was
`cece47874d9116956f3926cb158a854a67a7fd8859bc113fc54163138dbe4813`.
Its 5,604-file inventory SHA-256 was
`e17806dfdb689dc41ecd2866558ac6de90f9b9fb728be9abcd6c9b2ca8731cdf`.
All five private trials passed the single-GPU water DF-RKS LDA/VWN comparison
against CPU PySCF, including GPU XC arrays and module restoration. Maximum
absolute energy and gradient component differences were 3.70e-13 Eh and
8.67e-10 Eh/Bohr (limits 1e-8 and 2e-6 respectively).

The installed files, permissions and module were verified. Public single-GPU
reruns passed on **16V100, 8V100V0 and 8A100M40**. The 4V100 and 8A100M80
reruns were cancelled before allocation. No multi-GPU coverage is implied.
The tested V100 driver used CUDA 12 minor compatibility; the result does not
guarantee arbitrary PTX JIT support or other workloads.
