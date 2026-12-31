#!/usr/bin/env bash
# Each host MPI rank enters the candidate SIF; scratch is in the project tree.
set -euo pipefail
output=${SAI_LAMMPS_ACCEPTANCE_TASK:?}
program=${1:?}; shift
settings=$(/usr/bin/python3 -B "$output/control/lammps_acceptance.py" guard "$output")
mapfile -t settings <<< "$settings"
lmp_prefix=${settings[0]}; dp_prefix=${settings[1]}; image=${settings[2]}
case "$program" in
  lmp) argv=("$lmp_prefix/bin/lmp" "$@") ;;
  inventory) argv=("$dp_prefix/bin/python" -B /acceptance/control/lammps_acceptance.py inventory /acceptance) ;;
  *) exit 2 ;;
esac
work=$(pwd -P)
[[ "$work" == "$output/results/"* ]]
runtime="${TMPDIR:?}/$(hostname -s)"
mkdir -p "$runtime" "$runtime/cache" "$runtime/cuda"
export APPTAINER_TMPDIR="$runtime" APPTAINER_CACHEDIR="$runtime/cache"
rank_env=(python3 -I -B "$output/control/sif_runtime.py" --rank-env lammps "TMPDIR=$runtime" "TMP=$runtime" "TEMP=$runtime"
          "CUDA_CACHE_PATH=$runtime/cuda" "XDG_CACHE_HOME=$runtime/cache"
          PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
          "SAI_MD_ALLOCATED_JOB=$SLURM_JOB_ID" "SAI_MD_ALLOCATED_NODE=$(hostname)"
          "SAI_LMP_PREFIX=$lmp_prefix" "SAI_LMP_IMAGE=$image" "SAI_LMP_PROGRAM=$program")
args=(--nv --no-home --no-mount bind-paths,home,cwd,tmp,hostfs --pwd /work)
for path in /usr /lib /lib64 /opt/devtools \
  /opt/apps/conda_env/deepmd-kit-3.2.0 /opt/apps/conda_env/VeloxChem/gpu \
  /opt/apps/plumed/plumed-2.10.1 "$dp_prefix"; do
  args+=(--bind "$path:$path:ro")
done
args+=(--bind "$output:/acceptance:ro" --bind "$work:/work:rw"
       --bind "$TMPDIR:$TMPDIR:rw" --bind "$runtime:/tmp:rw")
exec "${rank_env[@]}" -- "${args[@]}" "$image" /usr/bin/bash --noprofile --norc -c '
  set -euo pipefail
  driver=${LD_LIBRARY_PATH:-}
  source "$SAI_LMP_PREFIX/share/sai/runtime-env.sh"
  export LD_LIBRARY_PATH="$driver${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  [[ -n "${CUDA_VISIBLE_DEVICES:-}" && "$CUDA_VISIBLE_DEVICES" != -1 ]]
  if [[ "$SAI_LMP_PROGRAM" == lmp ]]; then
    rank=${OMPI_COMM_WORLD_RANK:?}
    binary="$SAI_LMP_PREFIX/bin/lmp"
    cpu=
    while read -r name value; do
      [[ "$name" != Cpus_allowed_list: ]] || cpu=$value
    done < /proc/self/status
    [[ -n "$cpu" ]]
    printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$rank" "$(hostname -s)" "$binary" \
      "$CUDA_VISIBLE_DEVICES" "$cpu" \
      "$(sha256sum "$binary" | cut -d " " -f 1)" "$SAI_LMP_IMAGE" > "/work/ranks/rank-$rank.tsv"
    if [[ "${2:-}" == -h ]]; then
      ldd "$binary" > "/work/ranks/ldd-$rank.txt"
      if grep -q "not found" "/work/ranks/ldd-$rank.txt"; then exit 1; fi
    fi
  fi
  exec "$@"
' bash "${argv[@]}"
