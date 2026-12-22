#!/usr/bin/env python3
"""Prepare, submit, and audit paired ABACUS SCF benchmarks."""

import argparse
from collections import Counter
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import statistics
import subprocess
import time

from remote_controller import TARGETS, safe_name, project_batch_directives, private_scratch, project_qos
from source_cache import checksum
from delivery_layout import PerformanceRegression, artifact_path, check_performance, load_artifact
from release_contract import validate_identity
from abacus_features import elpa_root
from runtime_controller import CPU_RANKFILE

ROOT = Path(os.environ.get("SAI_SOFTWARE_ROOT", Path.home() / "sai-hpc-software")).resolve()
CONTROL = Path(__file__).resolve()
SYSTEM_MODULE = "abacus/v3.9.0.26-sm70-auto"
SYSTEM_MODULES = (SYSTEM_MODULE, "abacus/develop-git-079fd0c-260724-sm70-auto")
MPI_MODULE = "openmpi/5.0.10-nvhpc26.3-gnu-cuda12-auto"
CPU_ELPA_MODULE = "elpa/2026.02.001-2603-gnu-auto"

# This identical host-MPI wrapper precedes both launch paths. The binding is
# inherited across exec/container entry; it is launch-time evidence, not an
# OpenMP per-thread profiler. Keep it inline in the checksum-pinned sbatch.
RANK_AFFINITY_PROBE = """import json, os, socket, sys
from pathlib import Path
rank = int(os.environ['OMPI_COMM_WORLD_RANK'])
cpus = sorted(os.sched_getaffinity(0))
topology = []
for cpu in cpus:
    root = Path('/sys/devices/system/cpu') / ('cpu' + str(cpu)) / 'topology'
    topology.append([cpu, int((root / 'physical_package_id').read_text()),
                     int((root / 'core_id').read_text())])
evidence = dict(schema=1, rank=rank, hostname=socket.gethostname(),
                local_rank=int(os.environ['OMPI_COMM_WORLD_LOCAL_RANK']),
                cpus=cpus, topology=topology,
                environment={key: os.environ[key] for key in
                             ('OMP_NUM_THREADS', 'OMP_PROC_BIND', 'OMP_PLACES', 'MAP_OPT')})
path = Path(os.environ['SAI_ABACUS_TRACE_DIR']) / ('affinity-' + str(rank) + '.json')
with path.open('x') as stream:
    json.dump(evidence, stream, sort_keys=True)
    stream.write('\\n')
output = path.parent.parent / 'rank-output' / ('rank.' + str(rank))
output.mkdir(parents=True)
for descriptor, name in ((1, 'stdout'), (2, 'stderr')):
    with (output / name).open('xb') as stream:
        os.dup2(stream.fileno(), descriptor)
os.execvp(sys.argv[1], sys.argv[1:])
"""

# MPI's combined output can interleave even a single line from two nodes.
# Keep the original streams and concatenate complete rank logs only after MPI
# exits. The same strict thread-count and SCF parsers then see intact records.
RANK_OUTPUT_COLLECT = """import sys
from pathlib import Path
root = Path(sys.argv[1]).resolve(strict=True)
ranks = int(sys.argv[2])
directories = list(root.rglob('rank.*'))
expected = {'rank.' + str(rank) for rank in range(ranks)}
if (len(directories) != ranks or {path.name for path in directories} != expected
        or len({path.parent for path in directories}) != 1
        or any(not path.is_dir() or path.resolve() != path for path in directories)):
    raise ValueError('missing or unexpected MPI rank output directories')
parent = directories[0].parent
for stream in ('stdout', 'stderr'):
    with Path(stream + '.log').open('x') as output:
        for rank in range(ranks):
            path = parent / ('rank.' + str(rank)) / stream
            if not path.is_file() or path.resolve() != path:
                raise ValueError('missing or untrusted MPI rank output stream')
            content = path.read_text()
            output.write(content)
            if content and not content.endswith('\\n'):
                output.write('\\n')
# ABACUS prints its node-local OpenMP report to stderr. Preserve the
# historical combined stdout.log input to the existing strict verifier.
with Path('stdout.log').open('a') as output:
    output.write(Path('stderr.log').read_text())
"""


def task_dir(run):
    path = ROOT / "runtime-tests" / safe_name("benchmark-" + safe_name(run))
    if path.resolve() != path:
        raise ValueError("benchmark directory must not contain symlinks")
    return path


def regular(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise ValueError(f"expected a regular absolute file without symlinks: {path}")
    return path


def dump(path, value):
    if path.resolve() != path:
        raise ValueError("metadata output must not follow symlinks")
    path.write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n")


def case_files(case):
    if not case.is_dir() or case.resolve() != case:
        raise ValueError("case must be an absolute materialized directory")
    files = {}
    for path in sorted(case.rglob("*")):
        if path.is_symlink() or (not path.is_file() and not path.is_dir()):
            raise ValueError("case must contain only materialized regular files")
        if any(part.startswith("OUT.") for part in path.relative_to(case).parts):
            raise ValueError("case contains previous calculation outputs")
        if path.is_file():
            files[str(path.relative_to(case))] = checksum(path)
    if not {"INPUT", "STRU"} <= files.keys() or len(files) > 256:
        raise ValueError("small case requires INPUT and STRU and at most 256 files")
    if sum((case / name).stat().st_size for name in files) > 64 * 1024**2:
        raise ValueError("materialized small case exceeds 64 MiB")
    for name in ("INPUT", "STRU"):
        for line in (case / name).read_text().splitlines():
            for token in re.split(r"#|//", line, maxsplit=1)[0].split():
                if token.startswith("/") or ".." in Path(token).parts:
                    raise ValueError("case references must remain inside the materialized directory")
    return files


def sequence(warmup, repeats):
    if not 1 <= warmup <= 10 or not 3 <= repeats <= 30:
        raise ValueError("require 1..10 warmup pairs and 3..30 measured pairs")
    runs = []
    for pair in range(warmup + repeats):
        measured = pair >= warmup
        index = pair - warmup if measured else pair
        for arm in (("system", "candidate") if pair % 2 == 0 else ("candidate", "system")):
            runs.append({"id": f"{'m' if measured else 'w'}{index:03d}-{arm}",
                         "arm": arm, "measured": measured, "pair": pair})
    return runs


def render_job(r, task):
    identity = validate_identity(r["identity"])
    if r["target"] != identity["target"] or r["version"] != identity["source_version"]:
        raise ValueError("benchmark target/version differs from its delivery identity")
    q = lambda value: shlex.quote(str(value))
    target = TARGETS[r["target"]]
    cpu = target["gpus"] == 0
    # The packaged two-node cases pass with 32 GiB/node (October 25 evidence).
    # Reserving 100 GiB blocked backfill on the 120 GiB nodes. Custom cases
    # retain the larger allowance because their workspace sizes are unknown.
    memory = '32G' if r.get('packaged_case') in ('pw', 'hse', 'deepks') else '100G'
    resource = (["#SBATCH --cpus-per-task=2", "#SBATCH --mem=" + memory] if cpu else
                ["#SBATCH --gpus-per-node=1"])
    mapping = ('export MAP_OPT="rankfile:file=$TMPDIR/cpu.rankfile"' if cpu else
               f"source /opt/sai_config/mps_mapping.d/{target['partition']}.bash")
    # One GPU rank per node inherits the Slurm cpuset. Explicit PRTE core
    # binding can choose cores outside that cpuset on the second 4V100 node.
    # The affinity audit still requires the site-prescribed physical core count.
    placement = ('--map-by "$MAP_OPT" --bind-to core' if cpu else
                 '--map-by ppr:1:node --bind-to none')
    # The old CPU reference module loads the unified NVIDIA ELPA. Its HSE
    # eigensolve fails on DSPRHBM; use the same qualified CPU library as the
    # candidate and retain the reference executable and comparison resources.
    reference_elpa = (["  module unload elpa/2026.02.001-2603-gnu",
                       f"  module load {CPU_ELPA_MODULE}"] if cpu else [])
    trace = ('printf "%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n" "$(hostname)" '
             '"$OMPI_COMM_WORLD_RANK" "$BENCH_TARGET" "$1" "${CUDA_VISIBLE_DEVICES:-}" '
             '"${OPAL_PREFIX:-}" > "$SAI_ABACUS_TRACE_DIR/rank-$OMPI_COMM_WORLD_RANK.tsv"; exec "$@"')
    lines = ["#!/usr/bin/env bash", f"#SBATCH --job-name=bench-abacus-{r['run_id']}",
             f"#SBATCH --partition={target['partition']}", f"#SBATCH --qos={project_qos(ROOT, r['target'])}",
             "#SBATCH --nodes=2", f"#SBATCH --ntasks={r['ranks']}",
             f"#SBATCH --ntasks-per-node={r['ranks_per_node']}", *resource,
             f"#SBATCH --time={r['minutes']}", f"#SBATCH --output={task}/slurm-%j.log",
             "#SBATCH --export=NIL", *project_batch_directives(ROOT, task), "set -euo pipefail",
             "# NIL removes HOME; restore the real account home required by Open MPI, never a scratch home.",
             f"export HOME={q(Path.home())}",
             "export USER=${SLURM_JOB_USER:?} LOGNAME=${SLURM_JOB_USER:?}",
             "export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
             'export LD_LIBRARY_PATH="" LD_PRELOAD=""',
             "unset APPTAINER_BIND APPTAINER_BINDPATH SINGULARITY_BIND SINGULARITY_BINDPATH",
             f"export SAI_SOFTWARE_ROOT={q(ROOT)} SAI_ABACUS_VERSION={q(r['version'])}",
             f"cd {q(task)}", f"python3 {q(CONTROL)} _verify {q(r['run_id'])}",
             'test "${SLURM_JOB_NUM_NODES:?}" = 2',
             f'test "${{SLURM_JOB_PARTITION:?}}" = {q(target["partition"])}',
             'test ! -e execution.id', 'printf "%s\\n" "$SLURM_JOB_ID" > execution.id',
             f"export SAI_ABACUS_IMAGE={q(r['artifact'])} BENCH_TARGET={q(r['target'])}",
             f"export TMPDIR={q(task / 'mpi-runtime')}", 'mkdir -p "$TMPDIR"',
             f"export APPTAINER_TMPDIR={q(task / 'apptainer-runtime')} APPTAINER_CACHEDIR={q(task / 'apptainer-cache')}",
             'mkdir -p "$APPTAINER_TMPDIR" "$APPTAINER_CACHEDIR"',
             "source /etc/profile.d/lmod.sh", "module purge",
             "module use /opt/modules/modulefiles/devtools", "module load apptainer/1.4.4",
             f"python3 {q(CONTROL)} _materialize {q(r['run_id'])}",
             "export SLURM_EXPORT_ENV=ALL OMPI_MCA_plm_slurm_args=--external-launcher",
             "export PRTE_MCA_plm_slurm_args=--external-launcher",
             *([CPU_RANKFILE] if cpu else []),
             "run_one() (", "set -euo pipefail", 'arm=$1; id=$2',
             'work="$PWD/runs/$id"', 'mkdir -p "$work/ranks"', 'cp -a input/. "$work/"',
             'export SAI_ABACUS_TRACE_DIR="$work/ranks"', 'cd "$work"',
             "source /etc/profile.d/lmod.sh", "module purge",
             "module use /opt/modules/modulefiles/apps",
             "module use /opt/modules/modulefiles/devtools",
             'if [[ "$arm" == system ]]; then',
             f'  module load {q(r["system_module"])}', *reference_elpa, 'fi',
             f"module load apptainer/1.4.4 {MPI_MODULE}", mapping,
             f"export OMP_NUM_THREADS={r['threads']}",
             "export OMP_PROC_BIND=true OMP_PLACES=cores",
             f'[[ "${{OPAL_PREFIX:?}}" == *-{r["dependency_isa"]} ]]',
             'module -t list > modules.log 2>&1',
             'if [[ "$arm" == system ]]; then', '  executable=$(command -v abacus)',
             '  executable=$(realpath -e -- "$executable")',
             '  "$executable" --info > info.log 2>&1', '  ldd "$executable" > ldd.log 2>&1',
             '  sha256sum "$executable" > executable.sha256',
             '  printf "%s\\n" "$executable" > executable.path',
             f'  command=(bash -c {q(trace)} bash "$executable")', "else",
             f"  executable={q(r['launcher'])}", '  command=("$executable")',
             '  "$executable" --info > info.log 2>&1', "fi",
             f'command=(python3 -c {q(RANK_AFFINITY_PROBE)} "${{command[@]}}")',
             'sha256sum "$SAI_ABACUS_IMAGE" > artifact.sha256',
             f"sha256sum {q(r['launcher'])} > launcher.sha256",
             f'read -r actual _ < artifact.sha256; [[ "$actual" == {r["artifact_sha256"]} ]]',
             f'read -r actual _ < launcher.sha256; [[ "$actual" == {r["launcher_sha256"]} ]]',
             f'/usr/bin/time -f %e -o wall-seconds.txt mpirun -np {r["ranks"]} '
             f'{placement} --report-bindings "${{command[@]}}" > launcher.log 2>&1',
             f'python3 -c {q(RANK_OUTPUT_COLLECT)} "$work/rank-output" {r["ranks"]}',
             'printf "%s\\n" "$SLURM_JOB_ID" > completed.job', ")"]
    lines += [f"run_one {s['arm']} {s['id']}" for s in r["runs"]]
    lines += ['echo ABACUS_BENCHMARK_RUNS_COMPLETED']
    return "\n".join(lines) + "\n"


def inspect_case(case, r):
    files = case_files(case)
    target = TARGETS[r["target"]]
    cpu = target["gpus"] == 0
    inputs = dict(re.findall(r"^[ \t]*(\w+)[ \t]+(\S+)", (case / "INPUT").read_text(), re.M))
    device = inputs.get("device", "cpu")
    allow_cpu = r.get("allow_cpu_case_on_gpu", False)
    if (inputs.get("calculation", "scf") != "scf" or device not in {"cpu", "gpu"} or
            (cpu and device != "cpu") or (not cpu and device == "cpu" and not allow_cpu)):
        raise ValueError("case must request SCF and the target's CPU/GPU device")
    scf = Path(r["scf_log"])
    reserved = {"ranks", "rank-output", "stdout.log", "stderr.log", "launcher.log",
                "wall-seconds.txt", "completed.job", "modules.log",
                "artifact.sha256", "launcher.sha256", "info.log", "ldd.log",
                "executable.sha256", "executable.path"}
    if scf.is_absolute() or ".." in scf.parts or (case / scf).exists():
        raise ValueError("SCF log must be a fresh relative output, absent from case inputs")
    if r.get("packaged_case") and str(scf) != f"OUT.{inputs.get('suffix', 'ABACUS')}/running_scf.log":
        raise ValueError("packaged SCF log does not match the INPUT suffix")
    if any((case / name).exists() for name in reserved):
        raise ValueError("case contains reserved benchmark evidence paths")
    return files, device


def prepare(args):
    task = task_dir(args.run_id)
    if task.exists() or args.minutes < 1 or args.system_module not in SYSTEM_MODULES:
        raise ValueError("choose a fresh run, positive wall limit, and the exact system module")
    artifact, launcher = regular(args.artifact), regular(args.launcher)
    candidate = load_artifact(ROOT, artifact, software="abacus", target=args.target)
    identity = candidate["identity"]
    if args.version != identity["source_version"] or artifact.name == "current.sif":
        raise ValueError("benchmark requires the pinned candidate's source version")
    if not launcher.is_relative_to(ROOT / "controller") or not os.access(launcher, os.X_OK):
        raise ValueError("launcher must be an executable trusted controller file")
    packaged = getattr(args, "packaged_case", None)
    if bool(args.case) == bool(packaged) or (packaged and packaged not in {"pw", "hse", "deepks"}):
        raise ValueError("choose exactly one materialized or packaged case")
    cpu = TARGETS[args.target]["gpus"] == 0
    allow_cpu = getattr(args, "allow_cpu_case_on_gpu", False) or packaged in {"hse", "deepks"}
    files, device = ((None, "cpu" if cpu or packaged != "pw" else "gpu") if packaged else
                     inspect_case(Path(args.case), dict(vars(args), allow_cpu_case_on_gpu=allow_cpu)))
    scf = Path(args.scf_log)
    if scf.is_absolute() or ".." in scf.parts:
        raise ValueError("SCF log must be a relative output")
    target = TARGETS[args.target]
    r = dict(vars(args), artifact=str(artifact), launcher=str(launcher), identity=identity,
             packaged_case=packaged, benchmark_case=packaged or "custom", nodes=2,
             artifact_sha256=candidate["sha256"], launcher_sha256=checksum(launcher),
             controller_sha256=checksum(CONTROL), case_files=files, case_device=device,
             allow_cpu_case_on_gpu=allow_cpu,
             ranks_per_node=4 if cpu else 1, ranks=8 if cpu else 2, threads=2 if cpu else 1,
             dependency_isa=target.get("dependency_isa", "avx512" if args.target in
                                       {"dsprhbm", "4v100-avx512"} else "avx2"),
             runs=sequence(args.warmup, args.repeats), schema=2, rank_output="direct-v1")
    task.mkdir(parents=True)
    (task / "results").mkdir()
    for name in ("mpi-runtime", "apptainer-runtime", "apptainer-cache"):
        private_scratch(task / name)
    if not packaged:
        shutil.copytree(Path(args.case), task / "input")
        if case_files(task / "input") != files:
            raise ValueError("case changed while being materialized")
    script = task / "job.sbatch"
    script.write_text(render_job(r, task))
    subprocess.run(["bash", "-n", str(script)], check=True)
    r["job_script_sha256"] = checksum(script)
    dump(task / "request.json", r)
    (task / "request.sha256").write_text(checksum(task / "request.json") + "\n")
    return task


def verify(task, *, check_controller=True):
    r = json.loads(regular(task / "request.json").read_text())
    if checksum(task / "request.json") != regular(task / "request.sha256").read_text().strip():
        raise ValueError("request checksum mismatch")
    candidate = load_artifact(ROOT, r["artifact"], software="abacus", target=r["target"])
    if (r.get("schema") != 2 or r.get("identity") != candidate["identity"] or
            r["version"] != candidate["identity"]["source_version"] or
            r["artifact_sha256"] != candidate["sha256"]):
        raise ValueError("benchmark request differs from its pinned delivery identity")
    pins = [(Path(r["launcher"]), "launcher_sha256"),
            (task / "job.sbatch", "job_script_sha256")]
    if check_controller:
        pins.append((CONTROL, "controller_sha256"))
    for path, key in pins:
        if checksum(regular(path)) != r[key]:
            raise ValueError(f"checksum mismatch: {key}")
    if ((not r["packaged_case"] and case_files(task / "input") != r["case_files"]) or
            r["runs"] != sequence(r["warmup"], r["repeats"])):
        raise ValueError("case or expected run sequence changed")
    return r


def transformed_input(source, r):
    if r["packaged_case"] == "pw" and r["case_device"] == "cpu":
        source = re.sub(r"^[ \t]*device[ \t]+\S+[^\n]*\n?", "", source, flags=re.M)
        source += "\ndevice cpu\n"
    return source


def materialize(task):
    """Run inside the allocation: copy only the pinned image's small case data."""
    r = verify(task)
    metadata = task / "results/input.json"
    if metadata.exists():
        raise ValueError("case materialization has already run")
    if r["packaged_case"]:
        case = task / "input"
        case.mkdir()
        prefix = r["identity"]["install_prefix"] + "/share/sai/benchmark-cases/" + r["packaged_case"]
        subprocess.run(["apptainer", "exec", "--cleanenv", "--no-home", "--no-mount",
                        "bind-paths,home,cwd,tmp,hostfs", "--pwd", "/case",
                        "--bind", "/usr:/usr:ro", "--bind", "/lib:/lib:ro", "--bind", "/lib64:/lib64:ro", "--bind",
                        f"{case}:/case:rw", r["artifact"], "/usr/bin/cp", "-a", prefix + "/.", "/case/"], check=True)
    source_files = case_files(task / "input")
    source = (task / "input/INPUT").read_bytes().decode()
    if r["packaged_case"]:
        (task / "input/INPUT").write_text(transformed_input(source, r))
    files, device = inspect_case(task / "input", r)
    if device != r["case_device"]:
        raise ValueError("materialized device differs from the pinned expectation")
    dump(metadata, dict(request_sha256=checksum(task / "request.json"),
                        artifact_sha256=r["artifact_sha256"], packaged_case=r["packaged_case"],
                        source_input=source, source_files=source_files, case_files=files, case_device=device))


def scf_metric(runs):
    sources = {"iteration_seconds" in run for run in runs if run["measured"]}
    if len(sources) != 1:
        raise ValueError("incomplete JSON SCF timing across measured runs")
    return "iteration_seconds" if True in sources else "rounded_iteration_seconds"


def parse_scf(stdout, scf, wall, timing_json=None):
    if "#SCF IS CONVERGED#" not in scf:
        raise ValueError("SCF did not converge")
    energies = re.findall(r"!FINAL_ETOT_IS\s+(\S+)\s+eV", scf)
    if not energies:
        raise ValueError("final SCF energy missing")
    times, in_table = [], False
    for line in stdout.splitlines():
        fields = line.split()
        if fields[:2] == ["ITER", "ETOT/eV"] and fields[-1:] == ["TIME/s"]:
            in_table = True
        elif in_table and fields and re.fullmatch(r"[A-Za-z]+\d+", fields[0]):
            if len(fields) != 5 or not all(math.isfinite(float(x)) for x in fields[1:]):
                raise ValueError("malformed or nonfinite SCF iteration")
            times.append(float(fields[-1]))
    energy, wall_seconds = float(energies[-1]), float(wall.strip())
    if (not times or any(t < 0 for t in times) or
            not all(math.isfinite(float(e)) for e in energies) or
            not all(math.isfinite(x) for x in (energy, wall_seconds)) or
            wall_seconds <= 0 or sum(times) <= 0):
        raise ValueError("missing or invalid finite positive SCF timing/energy")
    result = {"energy_ev": energy, "wall_seconds": wall_seconds,
              "rounded_iteration_seconds": round(sum(times), 8), "iterations": len(times)}
    if timing_json is not None:
        try:
            durations = [step["time"] for output in json.loads(timing_json)["output"]
                         for step in output["scf"]]
        except (KeyError, TypeError) as exc:
            raise ValueError("missing JSON SCF timing") from exc
        if len(durations) != len(times) or any(
                type(t) not in (int, float) or not math.isfinite(t) or t <= 0 or
                round(t, 2) != printed for t, printed in zip(durations, times)):
            raise ValueError("JSON SCF timing differs from TIME/s")
        result["iteration_seconds"] = math.fsum(durations)
    return result


def check_affinity(traces, rank_hosts, request):
    """Reject SMT-core overlap, unbound ranks and mismatched launch resources."""
    occupied, logical_cpus, local_ranks, result = {}, {}, {}, []
    for rank, trace in enumerate(traces):
        if not isinstance(trace, dict) or not isinstance(trace.get("environment"), dict):
            raise ValueError("rank affinity evidence must be an object with an environment")
        host = rank_hosts[rank]
        local = trace.get("local_rank")
        cpus, topology = trace.get("cpus"), trace.get("topology")
        env = trace.get("environment", {})
        map_opt = env.get("MAP_OPT")
        mapping = re.fullmatch(r"ppr:(\d+):node:pe=(\d+)", map_opt) if isinstance(map_opt, str) else None
        rankfile = (request["target"] == "dsprhbm" and
                    map_opt == "rankfile:file=" + str(task_dir(request["run_id"]) / "mpi-runtime/cpu.rankfile"))
        if (type(trace.get("schema")) is not int or trace["schema"] != 1 or
                type(trace.get("rank")) is not int or trace["rank"] != rank or
                trace.get("hostname") != host or type(local) is not int or
                not 0 <= local < request["ranks_per_node"] or
                (not rankfile and (not mapping or int(mapping[1]) != request["ranks_per_node"])) or
                env.get("OMP_NUM_THREADS") != str(request["threads"]) or
                env.get("OMP_PROC_BIND") != "true" or env.get("OMP_PLACES") != "cores"):
            raise ValueError("rank affinity identity, mapping or OpenMP environment mismatch")
        pe = request["threads"] if rankfile else int(mapping[2])
        if pe < request["threads"] or (request["target"] == "dsprhbm" and pe != request["threads"]):
            raise ValueError("rank affinity mapping has an invalid physical core count")
        if (not isinstance(cpus, list) or not cpus or
                any(type(cpu) is not int or cpu < 0 for cpu in cpus) or
                cpus != sorted(set(cpus)) or not isinstance(topology, list) or
                any(not isinstance(row, list) or len(row) != 3 or
                    any(type(item) is not int or item < 0 for item in row) for row in topology) or
                [row[0] for row in topology] != cpus):
            raise ValueError("rank affinity lacks a complete logical/physical CPU topology")
        cores = {(row[1], row[2]) for row in topology}
        if len(cores) != pe:
            raise ValueError("rank affinity is unbound or lacks the requested physical cores")
        if (cores & occupied.setdefault(host, set()) or
                set(cpus) & logical_cpus.setdefault(host, set()) or
                local in local_ranks.setdefault(host, set())):
            raise ValueError("rank affinity overlaps physical cores or repeats a local rank")
        occupied[host].update(cores)
        logical_cpus[host].update(cpus)
        local_ranks[host].add(local)
        result.append(dict(hostname=host, local_rank=local, cpus=cpus,
                           topology=topology, environment=env))
    if (len(local_ranks) != 2 or
            any(ranks != set(range(request["ranks_per_node"])) for ranks in local_ranks.values())):
        raise ValueError("rank affinity is incomplete across the two nodes")
    return sorted(result, key=lambda item: (item["hostname"], item["local_rank"]))


def verify_evidence(task, request):
    """Pure read-only recomputation for publication/cache validation."""
    task = Path(task)
    r = verify(task, check_controller=False)
    if request != r:
        raise ValueError("request differs from its pinned metadata")
    files, records, binaries = {}, [], set()
    reference_affinity = None

    def read(relative):
        path = regular(task / relative)
        files[str(relative)] = checksum(path)
        return path.read_text()

    job = read("execution.id").strip()
    if not job.isdigit() or read("job.id").strip() != job:
        raise ValueError("results are not from the submitted allocation")
    metadata = json.loads(read("results/input.json"))
    source_sha = hashlib.sha256(metadata["source_input"].encode()).hexdigest()
    expected_files = dict(metadata["source_files"], INPUT=hashlib.sha256(
        transformed_input(metadata["source_input"], r).encode()).hexdigest())
    if (metadata["request_sha256"] != checksum(task / "request.json") or
            metadata["artifact_sha256"] != r["artifact_sha256"] or
            metadata["packaged_case"] != r["packaged_case"] or
            metadata["case_device"] != r["case_device"] or
            metadata["source_files"]["INPUT"] != source_sha or metadata["case_files"] != expected_files or
            (not r["packaged_case"] and metadata["case_files"] != r["case_files"]) or
            inspect_case(task / "input", r) != (metadata["case_files"], r["case_device"])):
        raise ValueError("materialized case evidence differs from its pinned expectation")
    expected = {s["id"] for s in r["runs"]}
    if {p.name for p in (task / "runs").iterdir()} != expected:
        raise ValueError("missing or unexpected benchmark runs")
    for spec in r["runs"]:
        base = Path("runs") / spec["id"]
        if read(base / "completed.job").strip() != job:
            raise ValueError("run incomplete or allocation changed")
        for name in ("artifact", "launcher"):
            if read(base / (name + ".sha256")).split()[0] != r[name + "_sha256"]:
                raise ValueError(f"run {name} checksum mismatch")
        for name, sha in metadata["case_files"].items():
            files[str(base / name)] = checksum(regular(task / base / name))
            if files[str(base / name)] != sha:
                raise ValueError("run input differs from the shared case")
        modules = set(read(base / "modules.log").split())
        if MPI_MODULE not in modules or (spec["arm"] == "system" and r["system_module"] not in modules):
            raise ValueError("required exact module evidence is missing")
        executable = r["artifact"]
        info = read(base / "info.log")
        versions = re.findall(r"\bv?\d+\.\d+(?:\.\d+)*", info)
        if "ABACUS" not in info.upper() or not versions:
            raise ValueError("ABACUS numeric version evidence is missing")
        if spec["arm"] == "system":
            executable = read(base / "executable.path").strip()
            binary_sha = read(base / "executable.sha256").split()[0]
            if not Path(executable).is_absolute() or not re.fullmatch(r"[0-9a-f]{64}", binary_sha):
                raise ValueError("invalid system executable identity")
            binaries.add((executable, binary_sha))
            loader = read(base / "ldd.log")
            if not info.strip() or not loader.strip() or re.search(r"\bnot found\b", loader):
                raise ValueError("system version/loader evidence is missing")
            if r['target'] == 'dsprhbm' and (
                    CPU_ELPA_MODULE not in modules or not re.search(
                        rf'libelpa\S*\s+=>\s+{re.escape(elpa_root(r["target"]) + "/lib/")}', loader)):
                raise ValueError("CPU reference must load the partition-qualified CPU ELPA")
        hosts, rank_hosts, affinities = Counter(), [], []
        rank_dir = task / base / "ranks"
        expected_traces = ({f"rank-{i}.tsv" for i in range(r["ranks"])} |
                           {f"affinity-{i}.json" for i in range(r["ranks"])})
        if {p.name for p in rank_dir.iterdir()} != expected_traces:
            raise ValueError("incomplete rank traces")
        for rank in range(r["ranks"]):
            row = read(base / f"ranks/rank-{rank}.tsv").rstrip("\n").split("\t")
            if (len(row) != 6 or row[1:4] != [str(rank), r["target"], executable] or
                    not row[0] or not row[5].endswith("-" + r["dependency_isa"]) or
                    (TARGETS[r["target"]]["gpus"] and not row[4])):
                raise ValueError("rank trace does not match target/image/MPI")
            hosts[row[0]] += 1
            rank_hosts.append(row[0])
            affinities.append(json.loads(read(base / f"ranks/affinity-{rank}.json")))
        if len(hosts) != 2 or set(hosts.values()) != {r["ranks_per_node"]}:
            raise ValueError("ranks did not execute on both nodes")
        affinity = check_affinity(affinities, rank_hosts, r)
        if reference_affinity is None:
            reference_affinity = affinity
        elif affinity != reference_affinity:
            raise ValueError("CPU affinity or OpenMP resources changed between benchmark arms/runs")
        stdout = read(base / "stdout.log")
        reported_threads = re.findall(
            r"(?m)(?:^\s*|,\s*)OpenMP thread number:\s*(\d+)(?=,|\s*$)", stdout)
        if not reported_threads or set(reported_threads) != {str(r["threads"])}:
            raise ValueError("ABACUS reported OpenMP thread count differs from the request")
        timing = base / "abacus.json"
        result = parse_scf(stdout, read(base / r["scf_log"]),
                           read(base / "wall-seconds.txt"),
                           read(timing) if (task / timing).exists() else None)
        if r.get("rank_output") == "direct-v1":
            output = task / base / "rank-output"
            expected = {f"rank.{rank}" for rank in range(r["ranks"])}
            if {path.name for path in output.iterdir()} != expected:
                raise ValueError("missing or unexpected raw rank output")
            streams = {}
            for stream in ("stdout", "stderr"):
                chunks = []
                for rank in range(r["ranks"]):
                    directory = output / f"rank.{rank}"
                    if {path.name for path in directory.iterdir()} != {"stdout", "stderr"}:
                        raise ValueError("missing or unexpected raw rank streams")
                    content = read(base / "rank-output" / f"rank.{rank}" / stream)
                    chunks.append(content + ("\n" if content and not content.endswith("\n") else ""))
                streams[stream] = "".join(chunks)
            if (stdout != streams["stdout"] + streams["stderr"] or
                    read(base / "stderr.log") != streams["stderr"]):
                raise ValueError("collected log differs from the raw rank streams")
            read(base / "launcher.log")
        records.append(dict(spec, **result, nodes=dict(hosts), versions=versions,
                            affinity=affinity, reported_threads=int(reported_threads[0])))
    if len(binaries) != 1 or len({tuple(sorted(x["nodes"])) for x in records}) != 1:
        raise ValueError("system binary or allocation nodes changed")
    delta = max(x["energy_ev"] for x in records) - min(x["energy_ev"] for x in records)
    reference = None
    if r['packaged_case'] in ('hse', 'deepks'):
        # Upstream changes numerical results between releases. The old site
        # binary is a timing comparator; the candidate's pinned upstream case
        # supplies its scientific reference. Keep the same absolute tolerance.
        values = re.findall(r'^etotref\s+(\S+)\s*$', read('input/result.ref'), re.M)
        if len(values) != 1 or not math.isfinite(float(values[0])):
            raise ValueError('missing or invalid upstream energy reference')
        expected_energy = float(values[0])
        candidate_error = max(abs(x['energy_ev'] - expected_energy)
                              for x in records if x['arm'] == 'candidate')
        if candidate_error > 1e-5:
            raise ValueError('candidate SCF energy differs from upstream reference by more than 1e-5 eV')
        for arm in ('system', 'candidate'):
            energies = [x['energy_ev'] for x in records if x['arm'] == arm]
            if max(energies) - min(energies) > 1e-5:
                raise ValueError('SCF energy repeat spread exceeds 1e-5 eV')
        reference = dict(source='pinned upstream result.ref', energy_ev=expected_energy,
                         candidate_max_error_ev=candidate_error, tolerance_ev=1e-5)
    elif delta > 1e-5:
        raise ValueError("SCF energy difference exceeds 1e-5 eV")
    stats = {}
    metrics = ["wall_seconds", "rounded_iteration_seconds"]
    if scf_metric(records) == "iteration_seconds":
        metrics.append("iteration_seconds")
    for metric in metrics:
        stats[metric] = {}
        for arm in ("system", "candidate"):
            values = [x[metric] for x in records if x["measured"] and x["arm"] == arm]
            stats[metric][arm] = dict(median=statistics.median(values), min=min(values), max=max(values))
        stats[metric]["candidate_system_ratio"] = stats[metric]["candidate"]["median"] / stats[metric]["system"]["median"]
    return dict(schema=2, identity=r["identity"], job=job, request_sha256=checksum(task / "request.json"),
                    system_module=r["system_module"], case_device=r["case_device"],
                    system_binary=dict(zip(("path", "sha256"), next(iter(binaries)))),
                    benchmark_case=r["benchmark_case"], case_files=metadata["case_files"],
                    artifact_sha256=r["artifact_sha256"], launcher_sha256=r["launcher_sha256"],
                    controller_sha256=r["controller_sha256"], job_script_sha256=r["job_script_sha256"],
                    energy_spread_ev=delta, energy_reference=reference,
                    statistics=stats, runs=records, files=files,
                    timing_note=("Iteration times sum unrounded abacus.json SCF durations checked against TIME/s."
                                 if "iteration_seconds" in stats else
                                 "Iteration times sum the rounded SCF TIME/s column; wall measures mpirun only."),
                    affinity_note="Physical/logical CPU sets and OpenMP environment match for every host/local rank; "
                                  "binding is recorded before exec, not sampled per OpenMP worker thread.")


def verify_retest(task, request, evidence):
    """Bind a repeat to its initial, completed raw measurements.

    Call after verify_evidence for the repeat. New nodes are allowed within the
    same partition, but changing the candidate, baseline, input or resource
    contract cannot erase the first performance regression.
    """
    if not request["run_id"].endswith("-retest"):
        return None
    original_id = request["run_id"].removesuffix("-retest")
    if original_id.endswith("-retest"):
        raise ValueError("ABACUS performance permits only one canonical retest")
    original = task_dir(original_id)
    if Path(task) != task_dir(request["run_id"]) or not original.is_dir():
        raise ValueError("ABACUS retest requires its original benchmark run")
    first_request = verify(original, check_controller=False)
    fields = ("identity", "artifact", "artifact_sha256", "launcher", "launcher_sha256",
              "controller_sha256", "version", "target", "system_module", "packaged_case",
              "benchmark_case", "case_device", "nodes", "ranks", "ranks_per_node", "threads",
              "dependency_isa", "warmup", "repeats", "scf_log", "allow_cpu_case_on_gpu", "rank_output")
    if any(first_request.get(key) != request.get(key) for key in fields):
        raise ValueError("ABACUS retest changed the image, baseline, case or resource contract")
    first = verify_evidence(original, first_request)
    report = regular(original / "results/evidence.json")
    report_sha = checksum(report)
    status = json.loads(regular(original / "results/status.json").read_text())
    if (json.loads(report.read_text()) != first or
            regular(original / "results/evidence.sha256").read_text().strip() != report_sha or
            status.get("verified") is not True or status.get("state") != "COMPLETED" or
            status.get("exit_code") != "0:0" or status.get("job") != first["job"]):
        raise ValueError("ABACUS retest original results are incomplete or changed")
    if any(first[key] != evidence[key] for key in ("case_files", "system_binary")):
        raise ValueError("ABACUS retest changed the materialized inputs or baseline binary")
    return dict(run_id=original.name, evidence_sha256=report_sha, job=first["job"],
                runs=first["runs"])


def check_scf_performance(evidence, original):
    """Only a verified, previously passing short case can survive a noisy retest."""
    current = evidence["runs"]
    metric = scf_metric(current)

    def samples(runs, arm):
        return [r[metric] for r in runs if r["measured"] and r["arm"] == arm]

    candidate = samples(current, "candidate")
    baseline = samples(current, "system")
    median = statistics.median
    try:
        return check_performance(median(candidate), median(baseline))
    except PerformanceRegression:
        if original is None or median(baseline) >= 1:
            raise
        if metric != scf_metric(original["runs"]):
            raise
        previous = samples(original["runs"], "candidate")
        system = samples(original["runs"], "system")
        if median(system) >= 1:
            raise
        # A passing sibling can be rerun with the failing case. Require both
        # a clean first round and recovery within the repeat before pooling.
        check_performance(median(previous), median(system))
        check_performance(min(candidate), median(baseline))
        return check_performance(median(previous + candidate), median(system + baseline))


def analyze(task):
    # Invalidate only this run's old report before attempting fresh verification.
    for name in ("evidence.json", "evidence.sha256"):
        if (task / "results" / name).exists():
            regular(task / "results" / name).unlink()
    evidence = verify_evidence(task, verify(task))
    dump(task / "results/evidence.json", evidence)
    (task / "results/evidence.sha256").write_text(checksum(task / "results/evidence.json") + "\n")
    return evidence


def record_proof(task, r, proof=None):
    artifact = Path(r["artifact"])
    identity = validate_identity(r["identity"])
    if artifact != artifact_path(ROOT, identity, artifact.stem) or artifact.resolve() != artifact:
        raise ValueError("untrusted benchmark artifact")
    sidecar = regular(artifact.with_suffix(".json"))
    lock = sidecar.with_suffix(".benchmark.lock")
    if lock.resolve() != lock:
        raise ValueError("untrusted manifest lock")
    with lock.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        manifest = json.loads(sidecar.read_text())
        key = "benchmark_" + safe_name(r["benchmark_case"])
        if proof is None:
            if manifest.get(key, {}).get("run_id") != task.name:
                return
            manifest.pop(key)
        else:
            if (manifest.get("artifact") != str(artifact) or manifest.get("sha256") != r["artifact_sha256"] or
                    manifest.get("version") != r["version"] or manifest.get("target") != r["target"] or
                    manifest.get("identity") != identity or proof.get("identity") != identity):
                raise ValueError("benchmark artifact manifest mismatch")
            manifest[key] = proof
        temporary = sidecar.with_name(f".{sidecar.name}-{os.getpid()}.tmp")
        dump(temporary, manifest)
        os.replace(temporary, sidecar)


def monitor(args):
    task = task_dir(args.run_id)
    r = json.loads(regular(task / "request.json").read_text())
    record_proof(task, r)
    job = regular(task / "job.id").read_text().strip()
    if not job.isdigit() or args.timeout <= 0 or args.interval < 0:
        raise ValueError("invalid job or monitor interval")
    status = dict(job=job, state="MONITORING", exit_code=None, verified=False)
    dump(task / "results/status.json", status)
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        queued = subprocess.run(["squeue", "-h", "-j", job, "-o", "%T|%R"],
                                check=False, capture_output=True, text=True).stdout.strip()
        if not queued:
            rows = subprocess.run(["sacct", "-X", "-n", "-P", "-j", job, "-o", "JobIDRaw,State,ExitCode"],
                                  check=True, capture_output=True, text=True).stdout.splitlines()
            row = next((line.split("|") for line in rows if line.split("|")[0] == job), None)
            if row and len(row) >= 3 and row[1] not in {"RUNNING", "PENDING", "COMPLETING"}:
                status.update(state=row[1], exit_code=row[2])
                dump(task / "results/status.json", status)
                if row[1:3] != ["COMPLETED", "0:0"]:
                    return 1
                evidence = analyze(task)
                proof = {name: r[name] for name in ("identity", "artifact_sha256", "controller_sha256", "launcher",
                         "launcher_sha256", "job_script_sha256", "system_module", "benchmark_case", "case_device")}
                proof.update(verified=True, run_id=task.name, job=job, nodes=2, ranks=r["ranks"],
                             evidence_sha256=checksum(task / "results/evidence.json"))
                record_proof(task, r, proof)
                status["verified"] = True
                dump(task / "results/status.json", status)
                print(json.dumps(evidence["statistics"], sort_keys=True))
                return 0
        time.sleep(min(args.interval, 60, max(0, deadline - time.monotonic())))
    raise TimeoutError(f"benchmark monitor deadline reached; job {job} was not cancelled")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "render"):
        command = commands.add_parser(action, help="materialize inputs and script; do not submit")
        command.add_argument("run_id")
        command.add_argument("version")
        command.add_argument("target", choices=TARGETS)
        for name in ("artifact", "launcher", "system-module"):
            command.add_argument("--" + name, required=True)
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--case")
        source.add_argument("--packaged-case", choices=("pw", "hse", "deepks"))
        command.add_argument("--warmup", type=int, default=1)
        command.add_argument("--repeats", type=int, default=3)
        command.add_argument("--minutes", type=int, default=60)
        command.add_argument("--scf-log", default="OUT.autotest/running_scf.log")
        command.add_argument("--allow-cpu-case-on-gpu", action="store_true",
                             help="explicitly compare a CPU case using the GPU allocation's rank layout")
    for action in ("submit", "analyze", "_verify", "_materialize"):
        commands.add_parser(action).add_argument("run_id")
    command = commands.add_parser("monitor")
    command.add_argument("run_id")
    command.add_argument("--timeout", type=int, default=7200)
    command.add_argument("--interval", type=float, default=15)
    args = parser.parse_args()
    try:
        if args.action in {"prepare", "render"}:
            print(prepare(args))
        else:
            task = task_dir(args.run_id)
            if args.action == "submit":
                verify(task)
                if (task / "job.id").exists() or (task / "execution.id").exists():
                    raise ValueError("benchmark already submitted")
                result = subprocess.run(["sbatch", "--parsable", str(task / "job.sbatch")],
                                        check=True, capture_output=True, text=True, cwd=task)
                job = result.stdout.strip().split(";")[0]
                if not job.isdigit():
                    raise ValueError("invalid sbatch response")
                (task / "job.id").write_text(job + "\n")
                print(job)
            elif args.action == "analyze":
                print(json.dumps(analyze(task)["statistics"], sort_keys=True))
            elif args.action == "monitor":
                return monitor(args)
            elif args.action == "_materialize":
                materialize(task)
            else:
                verify(task)
    except (ValueError, OSError, KeyError, IndexError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"benchmark: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
