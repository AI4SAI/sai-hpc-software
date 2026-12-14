#!/bin/bash
#SBATCH --job-name=g4-pack
#SBATCH --account=proj-sai-hpc-software
#SBATCH --partition=16V100
#SBATCH --qos=flood-1o2gpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus-per-node=1
#SBATCH --time=00:20:00
#SBATCH --output=logs/pack-%j.log
set -euo pipefail
umask 077
cd "${SLURM_SUBMIT_DIR:?}"
test "$SLURM_JOB_ACCOUNT" = proj-sai-hpc-software
test "$1" -gt 0
scontrol show job -o "$SLURM_JOB_ID"
date -Is
build=$PWD/work/$1
recipe=$PWD/recipe
inputs=$PWD/inputs
out=$PWD/work/$SLURM_JOB_ID
mkdir "$out"
export CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3
export PATH="$CUDA_HOME/bin:/usr/bin:/bin" LD_LIBRARY_PATH="$CUDA_HOME/lib64"
unset PYTHONPATH PYTHONHOME
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
(cd "$inputs" && sha256sum -c "$recipe/inputs.sha256" -c "$recipe/source.sha256")
(cd "$build" && sha256sum -c built.sha256)
cd "$out"
export APPTAINER_TMPDIR="$out" APPTAINER_CACHEDIR="$out/cache"
tmp=$(mktemp -d /tmp/g4pack.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
export TMPDIR="$tmp"
prefix=$tmp/export/opt/apps/gpu4pyscf/1.9.1
tar xzf "$inputs/geometric-1.1.tar.gz" -C "$tmp"
(cd "$tmp" && python3 "$recipe/stage.py" "$inputs" "$build" "$prefix")
python3 "$recipe/audit.py" "$build" "$prefix" >audit.log 2>&1
(cd "$prefix" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) >files.sha256
wc -l files.sha256
app=/opt/devtools/apptainer/1.4.4/bin/apptainer
mksquashfs "$tmp/export" "$tmp/root.sqfs" -noappend -all-root -no-xattrs -processors 2 >squashfs.log
"$app" sif new gpu4pyscf.sif
"$app" sif add --datatype 4 --partfs 1 --parttype 2 --partarch 2 --groupid 1 gpu4pyscf.sif "$tmp/root.sqfs"
"$app" sif list gpu4pyscf.sif | tee sif.txt
sha256sum gpu4pyscf.sif files.sha256 | tee artifact.sha256
python3 "$recipe/prepare.py" "$1" "$SLURM_JOB_ID" "$SLURM_SUBMIT_DIR/admin"
date -Is
