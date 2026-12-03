#!/usr/bin/env bash
# Host-MPI launcher for a verified CP2K SIF.
set -euo pipefail
: "${SAI_SOFTWARE_ROOT:?load the generated CP2K module first}"
: "${SAI_CP2K_IMAGE:?load a pinned identity-aware CP2K module first}"
: "${SLURM_JOB_PARTITION:?CP2K auto selection requires a Slurm allocation}"

case "$SLURM_JOB_PARTITION" in
  DSPRHBM) target=dsprhbm; gpu=false ;;
  4V100) target=4v100-avx512; gpu=true ;;
  16V100) target=16v100-avx2; gpu=true ;;
  8V100V0) target=8v100v0-avx512; gpu=true ;;
  *) echo "unsupported CP2K partition: $SLURM_JOB_PARTITION" >&2; exit 2 ;;
esac

[[ ! -L "$SAI_CP2K_IMAGE" ]] || exit 2
image=$(realpath -e -- "$SAI_CP2K_IMAGE")
[[ "$image" == "$SAI_CP2K_IMAGE" ]] || exit 2
launcher_control=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
prefix=$(python3 "$launcher_control/delivery_layout.py" runtime "$SAI_SOFTWARE_ROOT" "$image" cp2k "$target")

workdir=$(pwd -P)
host_tmp=$(realpath -m -- "${TMPDIR:?set a host MPI TMPDIR below SAI_SOFTWARE_ROOT/runtime}")
runtime_root=$(realpath -m -- "$SAI_SOFTWARE_ROOT/runtime")
case "$host_tmp" in "$runtime_root"/*) ;; *) echo "unsafe MPI TMPDIR" >&2; exit 2 ;; esac
[[ -d "$host_tmp" && ! -L "$host_tmp" ]] || exit 2
job=${SLURM_JOB_ID:-manual}; node=${SLURM_NODEID:-0}; rank=${OMPI_COMM_WORLD_RANK:-${PMIX_RANK:-0}}
[[ "$job" =~ ^[A-Za-z0-9_.-]+$ && "$node" =~ ^[0-9]+$ && "$rank" =~ ^[0-9]+$ ]] || exit 2
job_runtime="$SAI_SOFTWARE_ROOT/runtime/jobs/$job"
rank_runtime="$job_runtime/$node-$rank"
mkdir -p "$rank_runtime/cache"
export APPTAINER_TMPDIR="$rank_runtime" APPTAINER_CACHEDIR="$rank_runtime/cache"
cleanup() { rm -rf -- "$rank_runtime" 2>/dev/null || true; rmdir -- "$job_runtime" 2>/dev/null || true; }
trap cleanup EXIT

trace=
if [[ -n "${SAI_CP2K_TRACE_DIR:-}" ]]; then
  trace=$(realpath -m -- "$SAI_CP2K_TRACE_DIR")
  [[ "$trace" == "$SAI_SOFTWARE_ROOT/runtime-tests/"* && -d "$trace" && ! -L "$trace" ]] || exit 2
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$(hostname -s)" "$rank" "$target" "$image" \
    "${CUDA_VISIBLE_DEVICES:-}" "${MPI_HOME:?host MPI module required}" > "$trace/rank-$rank.tsv"
fi

args=(apptainer exec --cleanenv --no-home --no-mount bind-paths,home,cwd,tmp,hostfs --pwd /work)
[[ "$gpu" == true ]] && args+=(--nv)
if [[ -n "${trace:-}" ]]; then
  args+=(--bind "$trace:/sai-cp2k-trace:rw" --env "SAI_CP2K_TRACE_RANK=$rank"
         --env "SAI_CP2K_TRACE_GPU=$gpu")
fi
for path in /usr /lib /lib64 /opt/devtools; do args+=(--bind "$path:$path:ro"); done
site_paths=$(python3 "$launcher_control/remote_controller.py" cp2k)
while IFS= read -r path; do [[ -z "$path" ]] || args+=(--bind "$path:$path:ro"); done <<< "$site_paths"
args+=(--bind "$workdir:/work:rw" --bind "$rank_runtime:/runtime:rw"
       --bind "$host_tmp:$host_tmp:rw" --env "TMPDIR=$host_tmp"
       --env "OMP_NUM_THREADS=${OMP_NUM_THREADS:-1}")
while IFS= read -r name; do
  case "$name" in
    SLURM_*|OMPI_*|OPAL_*|PMIX_*|PMI_*|PRTE_*|UCX_*|NCCL_*|CUDA_*|NVIDIA_VISIBLE_DEVICES|FI_*|OMP_*)
      [[ "$name" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || exit 2
      args+=(--env "$name=${!name}") ;;
  esac
done < <(compgen -e)
"${args[@]}" "$image" /usr/bin/bash --noprofile --norc -c \
  'set -eo pipefail
   driver=${LD_LIBRARY_PATH:-}; source "$1"
   export LD_LIBRARY_PATH="${LD_LIBRARY_PATH}${driver:+:$driver}"
   if [[ -n "${SAI_CP2K_TRACE_RANK:-}" ]]; then
     trace=/sai-cp2k-trace
     rank=$SAI_CP2K_TRACE_RANK
     LC_ALL=C ldd "$2" > "$trace/ldd-$rank.txt"
     : > "$trace/libraries-$rank.tsv"
     while IFS= read -r line; do
       [[ "$line" == *" => "* ]] || continue
       soname=${line%% => *}; soname=${soname//[[:space:]]/}
       library=${line#* => }; library=${library% (*}
       case "$soname" in
         libmpi.so.*|libcusolverMp.so.*|libnccl.so.*|libcudart.so.*|libcuda.so.*)
           digest=$(sha256sum -- "$library")
           printf "%s\t%s\t%s\n" "$soname" "${digest%% *}" "$(readlink -f -- "$library")" \
             >> "$trace/libraries-$rank.tsv" ;;
       esac
     done < "$trace/ldd-$rank.txt"
     if [[ "$SAI_CP2K_TRACE_GPU" == true ]]; then
       nvidia-smi --id="${CUDA_VISIBLE_DEVICES:?}" \
         --query-gpu=index,uuid,pci.bus_id,name,driver_version --format=csv,noheader \
         > "$trace/gpu-$rank.csv"
     fi
   fi
   exec "$2" "${@:3}"' \
  bash "$prefix/share/sai/runtime-env.sh" "$prefix/bin/cp2k.psmp" "$@"
