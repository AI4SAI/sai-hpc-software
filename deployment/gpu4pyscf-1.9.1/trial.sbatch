#!/bin/bash
#SBATCH --job-name=g4-trial
#SBATCH --account=proj-sai-hpc-software
#SBATCH --partition=16V100
#SBATCH --qos=flood-1o2gpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus-per-node=1
#SBATCH --time=00:15:00
#SBATCH --output=logs/trial-%j.log
set -euo pipefail
umask 077
cd "${SLURM_SUBMIT_DIR:?}"
test "$SLURM_JOB_ACCOUNT" = proj-sai-hpc-software
scontrol show job -o "$SLURM_JOB_ID"
date -Is
root=$PWD/trial
mkdir -p "$root"
for action in check install verify install; do
    bash admin/install.sh "$action" --root "$root"
done
date -Is
