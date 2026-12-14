#!/bin/bash
#SBATCH --job-name=g4-build
#SBATCH --account=proj-sai-hpc-software
#SBATCH --partition=16V100
#SBATCH --qos=flood-1o2gpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus-per-node=1
#SBATCH --time=00:45:00
#SBATCH --output=logs/build-%j.log
set -euo pipefail
umask 077
cd "${SLURM_SUBMIT_DIR:?}"
job=${SLURM_JOB_ID:?}
test "$SLURM_JOB_ACCOUNT" = proj-sai-hpc-software
scontrol show job -o "$job"
date -Is
lscpu
nvidia-smi --query-gpu=name,driver_version,uuid --format=csv
base=/org/org-open-sai/proj-sai-hpc-software/containers/base/minimal-v1.sif
echo "9c33054b3cefc4fe75605d1624cfe23b218f302d2a14f69da2b7f47f6b7fe3ae  $base" | sha256sum -c -
app=/opt/devtools/apptainer/1.4.4/bin/apptainer
"$app" version
run=$PWD/work/$job
mkdir "$run" "$run/tmp" "$run/cache"
export APPTAINER_TMPDIR="$run/tmp" APPTAINER_CACHEDIR="$run/cache"
unset APPTAINER_BIND APPTAINER_BINDPATH SINGULARITY_BIND SINGULARITY_BINDPATH
args=(exec --cleanenv --containall --no-home --no-mount bind-paths,home,cwd,tmp,hostfs --pwd /workspace)
for path in /usr /lib /lib64 /opt/devtools /etc/alternatives; do
    args+=(--bind "$path:$path:ro")
done
"$app" "${args[@]}" --bind "$PWD/recipe:/control:ro" --bind "$PWD/inputs:/input:ro" \
    --bind "$run:/workspace:rw" "$base" /bin/bash /control/compile.sh
date -Is
