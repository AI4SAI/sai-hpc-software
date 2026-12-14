#!/bin/bash
#SBATCH --job-name=g4-water
#SBATCH --account=proj-sai-hpc-software
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus-per-node=1
#SBATCH --time=00:12:00
#SBATCH --output=logs/water-%j.log
set -eo pipefail
umask 077
source /etc/profile.d/lmod.sh
module purge
set -u
test "${SLURM_JOB_ACCOUNT:?}" = proj-sai-hpc-software
base=${SLURM_SUBMIT_DIR:?}
job=${SLURM_JOB_ID:?}
scontrol show job -o "$job"
date -Is
lscpu
taskset -pc $$
echo "CVD=${CUDA_VISIBLE_DEVICES:?}"
nvidia-smi --query-gpu=name,uuid,pci.bus_id,driver_version,memory.total --format=csv
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
tmp=$(mktemp -d /tmp/g4-water.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
export TMPDIR="$tmp" CUPY_CACHE_DIR="$tmp/cupy" CUDA_CACHE_PATH="$tmp/cuda" XDG_CACHE_HOME="$tmp"
export PYSCF_TMPDIR="$tmp"
cd "$tmp"
root="$base/trial"
bash "$base/admin/install.sh" verify --root "$root"
# SAI Lmod reads optional LD_LIBRARY_PATH even when it is unset.
set +u
module use "$root/opt/modules/modulefiles/apps"
name=gpu4pyscf/1.9.1
module show "$name"
module help "$name"
module whatis "$name"
snapshot() {
    for var in PATH PYTHONPATH LD_LIBRARY_PATH CUDA_HOME CUDA_PATH GPU4PYSCF_ROOT; do
        printf '%s=%s\n' "$var" "${!var-unset}"
    done
}
snapshot >before
module load "$name"
set -u
test "$GPU4PYSCF_ROOT" = "$root/opt/apps/gpu4pyscf/1.9.1"
test "$(command -v gpu4pyscf-python)" = "$GPU4PYSCF_ROOT/bin/gpu4pyscf-python"
gpu4pyscf-python "$base/recipe/accept.py" "$base/admin/release.json" "$tmp/result.json"
set +u
module unload "$name"
snapshot >after
cmp before after
module unuse "$root/opt/modules/modulefiles/apps"
set -u
cp result.json "$base/logs/result-$job.json"
echo MODULE_RESTORE_PASS
date -Is
