"""Regression checks for the paired ABACUS benchmark driver."""

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "controller"))
import abacus_benchmark as benchmark
from source_cache import checksum
from delivery_layout import CONTRACT_SCHEMA, artifact_path
from release_contract import make_identity


class BenchmarkTests(unittest.TestCase):
    def test_subsecond_retest_requires_independent_support(self):
        def report(candidate, system):
            return dict(runs=[dict(measured=True, arm=arm, rounded_iteration_seconds=t)
                              for arm, times in (("candidate", candidate), ("system", system))
                              for t in times])

        # Daily 50875376547, DSPRHBM HSE and DeePKS.
        first = report([.54, .55, .55], [9.79, .55, .65])
        repeat = report([3.94, .54, 1.01], [.68, .57, .65])
        self.assertAlmostEqual(benchmark.check_scf_performance(repeat, first), .55 / .65)
        for current, original in (
            (repeat, None),
            (report([.72] * 3, [.65, .64, .66]), report([.71, .72, 4.01], [.63, .68, .65])),
            (report([.8] * 3, [.65] * 3), first),
            (report([1, 2, 3], [1] * 3), report([1] * 3, [1] * 3)),
            (report([.6, .9, .9], [.6] * 3), report([.8] * 3, [.75] * 3)),
        ):
            with self.subTest(current=current), self.assertRaises(benchmark.PerformanceRegression):
                benchmark.check_scf_performance(current, original)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.addCleanup(patch.stopall)
        patch.object(benchmark, "ROOT", self.root).start()
        self.launcher = self.root / "controller/reviewed/abacus"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("#!/bin/sh\nexit 0\n")
        self.launcher.chmod(0o755)
        self.case = self.root / "small-case"
        self.case.mkdir()
        (self.case / "INPUT").write_text("INPUT_PARAMETERS\ncalculation scf\ndevice gpu\nsuffix autotest\n")
        (self.case / "STRU").write_text("ATOMIC_SPECIES\nSi 28 Si.upf\n")
        (self.case / "Si.upf").write_text("materialized pseudopotential fixture\n")

    def args(self, target="8v100v0-avx512", **changes):
        identity = make_identity("abacus", "development", "develop", "a" * 40, "v1", "b" * 64, target)
        artifact = artifact_path(self.root, identity, "candidate")
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"pinned candidate")
        benchmark.dump(artifact.with_suffix(".json"), dict(artifact=str(artifact), sha256=checksum(artifact),
                       version="v1", target=target, build_verified=True, software="abacus",
                       identity=identity, source_sha=identity["source_sha"], recipe_sha256=identity["recipe_sha256"],
                       contract_schema=CONTRACT_SCHEMA))
        if benchmark.TARGETS[target]["gpus"] == 0:
            (self.case / "INPUT").write_text("INPUT_PARAMETERS\ncalculation scf\ndevice cpu\n")
        values = dict(action="prepare", run_id="comparison", version="v1", target=target,
                      artifact=str(artifact), launcher=str(self.launcher), system_module=benchmark.SYSTEM_MODULE,
                      case=str(self.case), packaged_case=None, warmup=1, repeats=3, minutes=30,
                      scf_log="OUT.autotest/running_scf.log")
        values.update(changes)
        return argparse.Namespace(**values)

    def affinity(self, request, rank, pe=None):
        if pe is None:
            pe = request["threads"] if request["target"] == "dsprhbm" else 4
        local = rank % request["ranks_per_node"]
        cpus = list(range(local * pe, (local + 1) * pe))
        return dict(schema=1, rank=rank, hostname=f"node{rank // request['ranks_per_node']}",
                    local_rank=local, cpus=cpus, topology=[[cpu, 0, cpu] for cpu in cpus],
                    environment=dict(OMP_NUM_THREADS=str(request["threads"]), OMP_PROC_BIND="true",
                                     OMP_PLACES="cores", MAP_OPT=f"ppr:{request['ranks_per_node']}:node:pe={pe}"))

    def test_all_partitions_use_the_shared_identity_and_compiled_prefix(self):
        for target in ("dsprhbm", "4v100-avx512", "16v100-avx2", "8v100v0-avx512"):
            args = self.args(target, run_id=target, packaged_case="pw", case=None)
            (self.case / "INPUT").write_text("INPUT_PARAMETERS\ncalculation scf\ndevice gpu\nsuffix autotest\n")
            task = benchmark.prepare(args)
            request = benchmark.verify(task)
            identity = request["identity"]
            script = (task / 'job.sbatch').read_text()
            if target == 'dsprhbm':
                self.assertIn('#SBATCH --mem=32G\n', script)
            else:
                self.assertNotIn('#SBATCH --mem=', script)
            self.assertEqual(Path(request["artifact"]), artifact_path(self.root, identity, "candidate"))
            self.assertEqual(identity["partition"], benchmark.TARGETS[target]["partition"])
            calls = []
            def copy(argv, **kwargs):
                calls.append(argv)
                shutil.copytree(self.case, task / "input", dirs_exist_ok=True)
            with patch.object(benchmark.subprocess, "run", side_effect=copy):
                benchmark.materialize(task)
            self.assertEqual(calls[0][-2], identity["install_prefix"] + "/share/sai/benchmark-cases/pw/.")

    def test_request_cannot_relabel_a_candidate_identity_even_with_new_request_checksum(self):
        task = benchmark.prepare(self.args())
        request = benchmark.verify(task)
        for field, value in (("schema", 1), ("version", "different"), ("identity", None)):
            altered = dict(request, **{field: value})
            benchmark.dump(task / "request.json", altered)
            (task / "request.sha256").write_text(checksum(task / "request.json") + "\n")
            with self.subTest(field=field), self.assertRaises(ValueError):
                benchmark.verify(task)

    def test_legacy_sidecar_and_forged_identity_are_not_upgraded_by_prepare(self):
        args = self.args()
        sidecar = Path(args.artifact).with_suffix(".json")
        original = json.loads(sidecar.read_text())
        for field, value in (("identity", None), ("source_sha", "f" * 40), ("contract_schema", 2)):
            benchmark.dump(sidecar, dict(original, **{field: value}))
            with self.subTest(field=field), self.assertRaises(ValueError):
                benchmark.prepare(args)
        self.assertFalse(benchmark.task_dir(args.run_id).exists())

    def results(self, task):
        request = json.loads((task / "request.json").read_text())
        if not (task / "results/input.json").exists():
            self.materialize(task)
        (task / "job.id").write_text("123\n")
        (task / "execution.id").write_text("123\n")
        for spec in request["runs"]:
            work = task / "runs" / spec["id"]
            shutil.copytree(task / "input", work)
            (work / "ranks").mkdir()
            (work / "OUT.autotest").mkdir()
            (work / "completed.job").write_text("123\n")
            for name in ("artifact", "launcher"):
                (work / f"{name}.sha256").write_text(f"{request[name + '_sha256']}  {request[name]}\n")
            (work / "modules.log").write_text(benchmark.MPI_MODULE + "\n" + benchmark.SYSTEM_MODULE + "\n")
            if request['target'] == 'dsprhbm':
                with (work / 'modules.log').open('a') as stream:
                    stream.write(benchmark.CPU_ELPA_MODULE + '\n')
            native = "/opt/software/abacus/system/bin/abacus"
            (work / "info.log").write_text("ABACUS v3.9.0.26\n")
            if spec["arm"] == "system":
                (work / "executable.path").write_text(native + "\n")
                (work / "executable.sha256").write_text("a" * 64 + "  " + native + "\n")
                (work / "ldd.log").write_text("libmpi => /opt/openmpi/lib/libmpi.so\n")
                if request['target'] == 'dsprhbm':
                    with (work / 'ldd.log').open('a') as stream:
                        stream.write('libelpa_openmp.so.19 => ' + benchmark.elpa_root('dsprhbm') +
                                     '/lib/libelpa_openmp.so.19\n')
            for rank in range(request["ranks"]):
                executable = native if spec["arm"] == "system" else request["artifact"]
                gpu = "0" if benchmark.TARGETS[request["target"]]["gpus"] else ""
                (work / "ranks" / f"rank-{rank}.tsv").write_text(
                    f"node{rank // request['ranks_per_node']}\t{rank}\t{request['target']}\t"
                    f"{executable}\t{gpu}\t/opt/openmpi-{request['dependency_isa']}\n")
                benchmark.dump(work / "ranks" / f"affinity-{rank}.json", self.affinity(request, rank))
            timing = (4 if spec["arm"] == "system" else 2) if spec["measured"] else 100
            (work / "stdout.log").write_text(
                f" OpenMP thread number: {request['threads']}\n"
                " ITER ETOT/eV EDIFF/eV DRHO TIME/s\n"
                f" CG1 -4.87155886e+03 0.0 1.5575e+00 {timing / 2}\n"
                f" CG2 -4.87155886e+03 0.0 1.5575e+00 {timing / 2}\n")
            for rank in range(request["ranks"]):
                output = work / "rank-output" / f"rank.{rank}"
                output.mkdir(parents=True)
                (output / "stdout").write_text((work / "stdout.log").read_text() if rank == 0 else "")
                (output / "stderr").write_text("")
            (work / "stderr.log").write_text("")
            (work / "launcher.log").write_text("MPI binding diagnostics\n")
            (work / "wall-seconds.txt").write_text(str(timing + 1))
            (work / "OUT.autotest/running_scf.log").write_text(
                "#SCF IS CONVERGED#\n!FINAL_ETOT_IS -4871.55886 eV\n")
        return request

    def materialize(self, task):
        def fake_copy(argv, **kwargs):
            self.assertEqual(argv[0], "apptainer")
            self.assertIn("/share/sai/benchmark-cases/", argv[-2])
            for bind in ("/usr:/usr:ro", "/lib:/lib:ro", "/lib64:/lib64:ro"):
                self.assertIn(bind, argv)
            shutil.copytree(self.case, task / "input", dirs_exist_ok=True)
            return subprocess.CompletedProcess(argv, 0)
        with patch.object(benchmark.subprocess, "run", side_effect=fake_copy):
            benchmark.materialize(task)

    def test_prepare_does_not_submit_and_pins_real_cpu_and_gpu_resources(self):
        for target in ("8v100v0-avx512", "dsprhbm"):
            with self.subTest(target=target):
                args = self.args(target, run_id=target)
                with patch.object(benchmark.subprocess, "run", wraps=subprocess.run) as run:
                    task = benchmark.prepare(args)
                self.assertEqual([call.args[0][0] for call in run.call_args_list], ["bash"])
                request = benchmark.verify(task)
                script = (task / "job.sbatch").read_text()
                self.assertIn(benchmark.SYSTEM_MODULE, script)
                self.assertIn(benchmark.MPI_MODULE, script)
                self.assertIn("/usr/bin/time -f %e", script)
                placement = ('--map-by "$MAP_OPT" --bind-to core' if target == 'dsprhbm'
                             else '--map-by ppr:1:node --bind-to none')
                self.assertIn(placement + ' --report-bindings', script)
                self.assertIn("export OMP_PROC_BIND=true OMP_PLACES=cores", script)
                self.assertIn("affinity-", script)
                self.assertIn("os.sched_getaffinity(0)", script)
                self.assertIn('cp -a input/. "$work/"', script)
                self.assertIn(str(task / "mpi-runtime"), script)
                self.assertIn("#SBATCH --export=NIL", script)
                self.assertIn(f"export HOME={Path.home()}", script)
                self.assertEqual(len(request["runs"]), 8)
                self.assertEqual([s["arm"] for s in request["runs"]],
                                 ["system", "candidate", "candidate", "system"] * 2)
                if target == "dsprhbm":
                    self.assertEqual((request["ranks"], request["threads"]), (8, 2))
                    self.assertIn("#SBATCH --ntasks-per-node=4", script)
                    self.assertNotIn("#SBATCH --gpus-per-node", script)
                    self.assertIn('module unload elpa/2026.02.001-2603-gnu', script)
                    self.assertIn('module load ' + benchmark.CPU_ELPA_MODULE, script)
                else:
                    self.assertEqual(request["dependency_isa"], "avx2")
                    self.assertIn("#SBATCH --gpus-per-node=1", script)
                    self.assertIn("#SBATCH --ntasks=2", script)
                    self.assertNotIn('module load ' + benchmark.CPU_ELPA_MODULE, script)

    def test_cpu_reference_rejects_old_or_wrong_elpa_even_with_successful_scf(self):
        task = benchmark.prepare(self.args('dsprhbm'))
        self.results(task)
        benchmark.analyze(task)
        work = task / 'runs/m000-system'
        loader = (work / 'ldd.log').read_text()
        modules = (work / 'modules.log').read_text()
        for wrong in ('/opt/devtools/elpa/elpa-2026.02.001-2603-gnu/nvidia',
                      '/opt/devtools/elpa/elpa-2026.02.001-2603-gnu-avx512/nvidia'):
            with self.subTest(library=wrong):
                (work / 'ldd.log').write_text(loader.replace(benchmark.elpa_root('dsprhbm'), wrong))
                with self.assertRaisesRegex(ValueError, 'partition-qualified CPU ELPA'):
                    benchmark.analyze(task)
        (work / 'ldd.log').write_text(loader)
        (work / 'modules.log').write_text(modules.replace(benchmark.CPU_ELPA_MODULE + '\n', ''))
        with self.assertRaisesRegex(ValueError, 'partition-qualified CPU ELPA'):
            benchmark.analyze(task)

    def test_analysis_excludes_warmup_and_hashes_raw_evidence(self):
        task = benchmark.prepare(self.args())
        self.results(task)
        evidence = benchmark.analyze(task)
        stats = evidence["statistics"]
        self.assertEqual(stats["rounded_iteration_seconds"]["candidate"], dict(median=2, min=2, max=2))
        self.assertEqual(stats["rounded_iteration_seconds"]["candidate_system_ratio"], 0.5)
        self.assertEqual(stats["wall_seconds"]["candidate_system_ratio"], 0.6)
        self.assertEqual(evidence["request_sha256"], checksum(task / "request.json"))
        self.assertEqual((task / "results/evidence.sha256").read_text().strip(), checksum(task / "results/evidence.json"))
        self.assertIn("runs/m000-system/OUT.autotest/running_scf.log", evidence["files"])
        self.assertIn("runs/m000-system/ranks/affinity-0.json", evidence["files"])
        self.assertEqual(evidence["runs"][0]["reported_threads"], 1)
        self.assertEqual(evidence["runs"][0]["affinity"][0]["cpus"], [0, 1, 2, 3])
        (task / "runs/w000-system/wall-seconds.txt").write_text("nan")
        with self.assertRaises(ValueError):
            benchmark.analyze(task)
        self.assertFalse((task / "results/evidence.json").exists())

    def test_packaged_science_uses_pinned_upstream_energy_across_versions(self):
        for case in ('hse', 'deepks'):
            with self.subTest(case=case):
                (self.case / 'INPUT').write_text('INPUT_PARAMETERS\ncalculation scf\ndevice cpu\nsuffix autotest\n')
                (self.case / 'result.ref').write_text('etotref -4871.55886\n')
                task = benchmark.prepare(self.args(run_id=case, case=None, packaged_case=case))
                request = self.results(task)
                for spec in request['runs']:
                    if spec['arm'] == 'system':
                        (task / 'runs' / spec['id'] / request['scf_log']).write_text(
                            '#SCF IS CONVERGED#\n!FINAL_ETOT_IS -4871.55882 eV\n')
                evidence = benchmark.analyze(task)
                self.assertGreater(evidence['energy_spread_ev'], 1e-5)
                self.assertEqual(evidence['energy_reference']['candidate_max_error_ev'], 0)
                self.assertIn('input/result.ref', evidence['files'])
                # Agreement with the old binary cannot excuse a wrong candidate.
                (task / 'runs/m000-candidate' / request['scf_log']).write_text(
                    '#SCF IS CONVERGED#\n!FINAL_ETOT_IS -4871.55882 eV\n')
                with self.assertRaisesRegex(ValueError, 'differs from upstream reference'):
                    benchmark.analyze(task)

    def test_packaged_science_rejects_missing_nonfinite_duplicate_or_wrong_reference(self):
        (self.case / 'INPUT').write_text('INPUT_PARAMETERS\ncalculation scf\ndevice cpu\nsuffix autotest\n')
        for index, value in enumerate(('', 'etotref nan\n', 'etotref -1\netotref -2\n', 'etotref -1\n')):
            with self.subTest(value=value):
                (self.case / 'result.ref').write_text(value)
                task = benchmark.prepare(self.args(run_id='reference-' + str(index), case=None, packaged_case='hse'))
                self.results(task)
                with self.assertRaises(ValueError):
                    benchmark.analyze(task)

    def test_analysis_rejects_incomplete_nonfinite_and_mismatched_evidence(self):
        cases = {
            "missing": ("wall-seconds.txt", None),
            "nan": ("wall-seconds.txt", "nan"),
            "energy": ("OUT.autotest/running_scf.log", "#SCF IS CONVERGED#\n!FINAL_ETOT_IS -1 eV\n"),
            "nan_energy": ("OUT.autotest/running_scf.log", "#SCF IS CONVERGED#\n!FINAL_ETOT_IS NaN eV\n"),
            "unconverged": ("OUT.autotest/running_scf.log", "!FINAL_ETOT_IS -4871.55886 eV\n"),
            "wrong_hash": ("artifact.sha256", "0" * 64),
            "changed_input": ("INPUT", "modified case"),
            "wrong_modules": ("modules.log", "abacus/auto\n"),
            "no_version": ("info.log", "ABACUS unknown build\n"),
            "wrong_image": ("ranks/rank-0.tsv", "node0\t0\t8v100v0-avx512\t/wrong.sif\t0\t/mpi-avx2\n"),
        }
        for name, (relative, value) in cases.items():
            with self.subTest(name=name):
                task = benchmark.prepare(self.args(run_id=name))
                self.results(task)
                path = task / "runs/m000-candidate" / relative
                if value is None:
                    path.unlink()
                else:
                    path.write_text(value)
                with self.assertRaises((ValueError, OSError)):
                    benchmark.analyze(task)

    def retest_pair(self):
        original = benchmark.prepare(self.args(run_id="comparison"))
        first_request = self.results(original)
        first = benchmark.analyze(original)
        benchmark.dump(original / "results/status.json",
                       dict(verified=True, state="COMPLETED", exit_code="0:0", job=first["job"]))
        repeat = benchmark.prepare(self.args(run_id="comparison-retest"))
        request = self.results(repeat)
        evidence = benchmark.analyze(repeat)
        return original, first_request, repeat, request, evidence

    def test_retest_reverifies_original_raw_results_and_binds_baseline_and_inputs(self):
        original, first_request, repeat, request, evidence = self.retest_pair()
        receipt = benchmark.verify_retest(repeat, request, evidence)
        self.assertEqual(receipt["run_id"], original.name)
        self.assertEqual(receipt["evidence_sha256"], checksum(original / "results/evidence.json"))
        self.assertIsNone(benchmark.verify_retest(original, first_request,
                                                 benchmark.verify_evidence(original, first_request)))
        for field, changed in (("system_binary", {"path": "/another/baseline", "sha256": "f" * 64}),
                               ("case_files", {"INPUT": "f" * 64})):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "inputs or baseline binary"):
                benchmark.verify_retest(repeat, request, dict(evidence, **{field: changed}))
        (original / "runs/m000-system/wall-seconds.txt").write_text("999")
        with self.assertRaisesRegex(ValueError, "incomplete or changed"):
            benchmark.verify_retest(repeat, request, evidence)

    def test_retest_cannot_change_resource_or_candidate_contract(self):
        original, _, repeat, request, evidence = self.retest_pair()
        for field, changed in (("artifact_sha256", "f" * 64), ("threads", 2),
                               ("repeats", 4), ("system_module", "abacus/changed")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "resource contract"):
                benchmark.verify_retest(repeat, dict(request, **{field: changed}), evidence)
        (original / "results/status.json").write_text('{"verified": false}')
        with self.assertRaisesRegex(ValueError, "incomplete or changed"):
            benchmark.verify_retest(repeat, request, evidence)

    def test_cpu_rankfile_requires_job_path_and_requested_core_count(self):
        task = benchmark.prepare(self.args("dsprhbm"))
        request = benchmark.verify(task)
        traces = [self.affinity(request, rank) for rank in range(request["ranks"])]
        hosts = [trace["hostname"] for trace in traces]
        rankfile = "rankfile:file=" + str(task / "mpi-runtime/cpu.rankfile")
        for trace in traces:
            trace["environment"]["MAP_OPT"] = rankfile
        self.assertEqual(len(benchmark.check_affinity(traces, hosts, request)), len(traces))
        traces[0]["environment"]["MAP_OPT"] = rankfile + ".other"
        with self.assertRaisesRegex(ValueError, "mapping"):
            benchmark.check_affinity(traces, hosts, request)
        traces[0]["environment"]["MAP_OPT"] = rankfile
        traces[0]["cpus"].pop()
        traces[0]["topology"].pop()
        with self.assertRaisesRegex(ValueError, "physical cores"):
            benchmark.check_affinity(traces, hosts, request)

    def test_analysis_rejects_missing_or_invalid_affinity_identity_and_openmp(self):
        cases = {
            "missing": None,
            "schema": lambda trace: trace.update(schema=2),
            "boolean_schema": lambda trace: trace.update(schema=True),
            "rank": lambda trace: trace.update(rank=1),
            "boolean_rank": lambda trace: trace.update(rank=False),
            "hostname": lambda trace: trace.update(hostname="another-node"),
            "local_rank": lambda trace: trace.update(local_rank=1),
            "negative_local_rank": lambda trace: trace.update(local_rank=-1),
            "boolean_local_rank": lambda trace: trace.update(local_rank=False),
            "threads": lambda trace: trace["environment"].update(OMP_NUM_THREADS="2"),
            "missing_threads": lambda trace: trace["environment"].pop("OMP_NUM_THREADS"),
            "unbound_omp": lambda trace: trace["environment"].update(OMP_PROC_BIND="false"),
            "omp_places": lambda trace: trace["environment"].update(OMP_PLACES="threads"),
            "missing_mapping": lambda trace: trace["environment"].pop("MAP_OPT"),
            "non_string_mapping": lambda trace: trace["environment"].update(MAP_OPT=4),
            "wrong_ranks_per_node": lambda trace: trace["environment"].update(MAP_OPT="ppr:2:node:pe=4"),
            "non_object_environment": lambda trace: trace.update(environment=[]),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                task = benchmark.prepare(self.args(run_id="affinity-" + name))
                self.results(task)
                path = task / "runs/m000-candidate/ranks/affinity-0.json"
                if mutate is None:
                    path.unlink()
                else:
                    trace = json.loads(path.read_text())
                    mutate(trace)
                    benchmark.dump(path, trace)
                with self.assertRaisesRegex(ValueError, "rank traces|affinity"):
                    benchmark.analyze(task)

    def test_analysis_rejects_non_object_affinity_json(self):
        task = benchmark.prepare(self.args())
        self.results(task)
        path = task / "runs/m000-candidate/ranks/affinity-0.json"
        for malformed in ([], None, 1, "not an object"):
            with self.subTest(malformed=malformed):
                benchmark.dump(path, malformed)
                with self.assertRaisesRegex(ValueError, "affinity evidence must be an object"):
                    benchmark.analyze(task)

    def test_analysis_rejects_missing_or_wrong_self_reported_threads(self):
        for name, replacement in (("missing", ""), ("wrong", "OpenMP thread number: 2"),
                                  ("mixed", "OpenMP thread number: 1\nOpenMP thread number: 2"),
                                  ("prefixed", "expected OpenMP thread number: 1"),
                                  ("suffixed", "OpenMP thread number: 1 is requested")):
            with self.subTest(name=name):
                task = benchmark.prepare(self.args(run_id="reported-" + name))
                self.results(task)
                path = task / "runs/m000-candidate/stdout.log"
                path.write_text(path.read_text().replace("OpenMP thread number: 1", replacement))
                with self.assertRaisesRegex(ValueError, "reported OpenMP thread count"):
                    benchmark.analyze(task)

    def test_analysis_accepts_abacus_embedded_thread_report(self):
        task = benchmark.prepare(self.args(run_id="reported-embedded"))
        self.results(task)
        path = task / "runs/m000-candidate/stdout.log"
        path.write_text(path.read_text().replace(
            "OpenMP thread number: 1",
            "Info: Local MPI proc number: 8,OpenMP thread number: 1,Total thread number: 8"))
        (path.parent / "rank-output/rank.0/stdout").write_text(path.read_text())
        evidence = benchmark.analyze(task)
        self.assertEqual(evidence["runs"][0]["reported_threads"], 1)

    def test_rank_output_preserves_split_writes_and_scientific_checks(self):
        task = benchmark.prepare(self.args(target="dsprhbm", run_id="rank-output"))
        request = self.results(task)
        work = task / "runs/m000-candidate"
        science = (work / "stdout.log").read_text()
        (work / "stdout.log").unlink()
        (work / "stderr.log").unlink()
        root = work / "rank-output"
        shutil.rmtree(root)
        for rank in range(request["ranks"]):
            directory = root / f"rank.{rank}"
            directory.mkdir(parents=True)
            # Each node's local root writes its header in several calls.
            # A combined MPI pipe can insert the other node's '4' after
            # 'OpenMP thread number:', falsely reporting four threads.
            content = ("Info: Local MPI proc number: 4,OpenMP thread number: 2,"
                       "Total thread number: 8" if rank in (0, 4) else "")
            (directory / "stdout").write_text(science if rank == 0 else "")
            (directory / "stderr").write_text(content + f"\ndiagnostic from rank {rank}\n")
        subprocess.run([sys.executable, "-c", benchmark.RANK_OUTPUT_COLLECT,
                        str(root), str(request["ranks"])], cwd=work, check=True)
        evidence = benchmark.analyze(task)
        self.assertTrue(all(run["reported_threads"] == 2 for run in evidence["runs"]))
        self.assertIn("diagnostic from rank 7", (work / "stderr.log").read_text())
        self.assertIn("diagnostic", (work / "stdout.log").read_text())
        self.assertIn("runs/m000-candidate/rank-output/rank.4/stderr", evidence["files"])
        # A real mismatched report must still fail after isolation.
        (work / "stdout.log").write_text((work / "stdout.log").read_text().replace(
            "OpenMP thread number: 2", "OpenMP thread number: 4", 1))
        with self.assertRaisesRegex(ValueError, "reported OpenMP thread count"):
            benchmark.analyze(task)

    def test_rank_output_rejects_missing_extra_or_linked_streams(self):
        for problem in ("missing-rank", "extra-rank", "missing-stderr", "symlink"):
            with self.subTest(problem=problem):
                work = self.root / problem
                root = work / "rank-output"
                for rank in range(2 if problem != "missing-rank" else 1):
                    directory = root / "1" / f"rank.{rank}"
                    directory.mkdir(parents=True)
                    (directory / "stdout").write_text("stdout\n")
                    (directory / "stderr").write_text("stderr\n")
                if problem == "extra-rank":
                    (root / "1/rank.2").mkdir()
                elif problem == "missing-stderr":
                    (root / "1/rank.1/stderr").unlink()
                elif problem == "symlink":
                    (root / "1/rank.1/stdout").unlink()
                    (root / "1/rank.1/stdout").symlink_to(root / "1/rank.0/stdout")
                completed = subprocess.run([sys.executable, "-c", benchmark.RANK_OUTPUT_COLLECT,
                                            str(root), "2"], cwd=work, capture_output=True)
                self.assertNotEqual(completed.returncode, 0)

    def test_verifier_detects_raw_rank_log_changes_after_collection(self):
        for problem in ("changed", "deleted", "extra"):
            with self.subTest(problem=problem):
                task = benchmark.prepare(self.args(run_id="raw-" + problem))
                self.results(task)
                root = task / "runs/m000-candidate/rank-output"
                if problem == "changed":
                    (root / "rank.1/stderr").write_text("changed after collection\n")
                elif problem == "deleted":
                    (root / "rank.1/stderr").unlink()
                else:
                    (root / "rank.2").mkdir()
                with self.assertRaises(ValueError):
                    benchmark.analyze(task)

    def test_analysis_rejects_wrong_physical_core_counts_and_incomplete_topology(self):
        cases = {
            "too_few": lambda trace: (trace["cpus"].pop(), trace["topology"].pop()),
            "unbound": lambda trace: (trace["cpus"].append(4), trace["topology"].append([4, 0, 4])),
            "smt_not_physical_cores": lambda trace: trace["topology"][3].__setitem__(2, 2),
            "missing_topology": lambda trace: trace["topology"].pop(),
            "wrong_topology_cpu": lambda trace: trace["topology"][3].__setitem__(0, 8),
            "duplicate_cpu": lambda trace: trace["cpus"].append(3),
            "mapping_zero_cores": lambda trace: trace["environment"].update(MAP_OPT="ppr:1:node:pe=0"),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                task = benchmark.prepare(self.args(run_id="cores-" + name))
                self.results(task)
                path = task / "runs/m000-candidate/ranks/affinity-0.json"
                trace = json.loads(path.read_text())
                mutate(trace)
                benchmark.dump(path, trace)
                with self.assertRaisesRegex(ValueError, "affinity"):
                    benchmark.analyze(task)

    def test_analysis_rejects_smt_sibling_overlap_and_repeated_local_rank(self):
        for name in ("smt_overlap", "logical_overlap", "local_rank", "cpu_pe_exceeds_threads"):
            with self.subTest(name=name):
                task = benchmark.prepare(self.args("dsprhbm", run_id=name))
                self.results(task)
                path = task / "runs/m000-candidate/ranks/affinity-1.json"
                trace = json.loads(path.read_text())
                if name == "smt_overlap":
                    # Logical CPUs 2/3 are distinct from rank 0's 0/1, but
                    # they are SMT siblings on the same two physical cores.
                    trace["topology"] = [[2, 0, 0], [3, 0, 1]]
                elif name == "logical_overlap":
                    # Reusing logical CPUs cannot pass by claiming different
                    # physical-core IDs in the second rank's JSON.
                    trace["cpus"] = [0, 1]
                    trace["topology"] = [[0, 0, 2], [1, 0, 3]]
                elif name == "local_rank":
                    trace["local_rank"] = 0
                else:
                    trace["environment"]["MAP_OPT"] = "ppr:8:node:pe=4"
                benchmark.dump(path, trace)
                with self.assertRaisesRegex(ValueError, "affinity"):
                    benchmark.analyze(task)

    def test_analysis_rejects_core_swaps_between_arms_or_only_in_warmup(self):
        for name in ("candidate_arm", "warmup_only", "one_measured_run"):
            with self.subTest(name=name):
                task = benchmark.prepare(self.args("dsprhbm", run_id=name))
                request = self.results(task)
                for spec in request["runs"]:
                    change = (spec["arm"] == "candidate" if name == "candidate_arm" else
                              not spec["measured"] if name == "warmup_only" else
                              spec["id"] == "m001-candidate")
                    if not change:
                        continue
                    ranks = task / "runs" / spec["id"] / "ranks"
                    first = json.loads((ranks / "affinity-0.json").read_text())
                    second = json.loads((ranks / "affinity-1.json").read_text())
                    # The node still uses the same cores without overlap;
                    # only the host/local-rank ownership has changed.
                    for key in ("cpus", "topology"):
                        first[key], second[key] = second[key], first[key]
                    benchmark.dump(ranks / "affinity-0.json", first)
                    benchmark.dump(ranks / "affinity-1.json", second)
                with self.assertRaisesRegex(ValueError, "changed between benchmark arms/runs"):
                    benchmark.analyze(task)

    def test_gpu_four_physical_cores_with_one_openmp_thread_and_smt_is_valid(self):
        task = benchmark.prepare(self.args())
        request = self.results(task)
        for spec in request["runs"]:
            for rank in range(request["ranks"]):
                path = task / "runs" / spec["id"] / "ranks" / f"affinity-{rank}.json"
                trace = json.loads(path.read_text())
                self.assertEqual(trace["environment"]["OMP_NUM_THREADS"], "1")
                self.assertEqual(trace["environment"]["MAP_OPT"], "ppr:1:node:pe=4")
                trace["cpus"] = list(range(8))
                trace["topology"] = [[cpu, 0, cpu % 4] for cpu in trace["cpus"]]
                benchmark.dump(path, trace)
        evidence = benchmark.analyze(task)
        self.assertEqual(evidence["runs"][0]["reported_threads"], 1)
        self.assertEqual(len(evidence["runs"][0]["affinity"][0]["cpus"]), 8)

    @unittest.skipUnless(hasattr(os, "sched_getaffinity") and Path("/sys/devices/system/cpu").is_dir(),
                         "Linux CPU affinity and sysfs are required")
    def test_inline_affinity_probe_reads_real_sysfs_and_execs_program(self):
        traces = self.root / "live-rank-traces"
        traces.mkdir()
        env = dict(os.environ, OMPI_COMM_WORLD_RANK="0", OMPI_COMM_WORLD_LOCAL_RANK="0",
                   SAI_ABACUS_TRACE_DIR=str(traces), OMP_NUM_THREADS="1", OMP_PROC_BIND="true",
                   OMP_PLACES="cores", MAP_OPT="ppr:1:node:pe=4")
        child = "import os; os.write(1, b'OpenMP thread number: '); os.write(1, b'1\\n'); os.write(2, b'rank warning\\n')"
        completed = subprocess.run([sys.executable, "-c", benchmark.RANK_AFFINITY_PROBE,
                                    sys.executable, "-c", child],
                                   env=env, check=True, capture_output=True, text=True)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(completed.stderr, "")
        output = self.root / "rank-output/rank.0"
        self.assertEqual((output / "stdout").read_text(), "OpenMP thread number: 1\n")
        self.assertEqual((output / "stderr").read_text(), "rank warning\n")
        trace = json.loads((traces / "affinity-0.json").read_text())
        self.assertEqual((trace["schema"], trace["rank"], trace["local_rank"]), (1, 0, 0))
        self.assertEqual(trace["hostname"], socket.gethostname())
        self.assertEqual(trace["cpus"], sorted(os.sched_getaffinity(0)))
        expected_topology = []
        for cpu in trace["cpus"]:
            topology = Path("/sys/devices/system/cpu") / f"cpu{cpu}" / "topology"
            expected_topology.append([cpu, int((topology / "physical_package_id").read_text()),
                                      int((topology / "core_id").read_text())])
        self.assertEqual(trace["topology"], expected_topology)
        self.assertEqual(trace["environment"], {key: env[key] for key in
                         ("OMP_NUM_THREADS", "OMP_PROC_BIND", "OMP_PLACES", "MAP_OPT")})
        # A nonzero executable exit status must propagate through the wrapper.
        env["OMPI_COMM_WORLD_RANK"] = "1"
        failed = subprocess.run([sys.executable, "-c", benchmark.RANK_AFFINITY_PROBE, "/bin/false"],
                                env=env, check=False, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 1)
        self.assertEqual(json.loads((traces / "affinity-1.json").read_text())["rank"], 1)

    def test_prepare_rejects_alias_symlink_and_insufficient_repeats(self):
        for overrides in ({"system_module": "abacus/auto"}, {"warmup": 0}, {"repeats": 2},
                          {"warmup": 11}, {"repeats": 31}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                benchmark.prepare(self.args(**overrides))
        (self.case / "linked.upf").symlink_to(self.case / "Si.upf")
        with self.assertRaisesRegex(ValueError, "materialized"):
            benchmark.prepare(self.args())

    def test_case_paths_ignore_abacus_comments_but_reject_external_references(self):
        structure = self.case / "STRU"
        structure.write_text("ATOMIC_SPECIES\nSi 28 Si.upf # /comment/only\n"
                             "LATTICE_CONSTANT\n1 // add lattice constant, 10.58 ang\n"
                             "ATOMIC_POSITIONS\nDirect //Cartesian or Direct coordinate.\n")
        self.assertEqual(benchmark.case_files(self.case)["STRU"], checksum(structure))
        for reference in ("/outside/Si.upf", "../Si.upf"):
            with self.subTest(reference=reference):
                structure.write_text(f"ATOMIC_SPECIES\nSi 28 {reference} // real path precedes comment\n")
                with self.assertRaisesRegex(ValueError, "case references"):
                    benchmark.case_files(self.case)

    def test_parse_real_stdout_last_column_and_reject_nan_iteration(self):
        stdout = "ITER ETOT/eV EDIFF/eV DRHO TIME/s\nCG1 -4.87155886e+03 0.0 1.5575e+00 0.34\n"
        scf = "#SCF IS CONVERGED#\n!FINAL_ETOT_IS -4871.55886 eV\n"
        parsed = benchmark.parse_scf(stdout, scf, "1.50")
        self.assertEqual(parsed["rounded_iteration_seconds"], 0.34)
        with self.assertRaises(ValueError):
            benchmark.parse_scf(stdout.replace("0.34", "NaN"), scf, "1.50")

    def test_json_timing_requires_matching_iterations_and_detects_hidden_slowdown(self):
        def sample(arm, times):
            stdout = "ITER ETOT/eV EDIFF/eV DRHO TIME/s\nCG1 -1 0 0 0.03\n"
            scf = "#SCF IS CONVERGED#\n!FINAL_ETOT_IS -1 eV\n"
            raw = json.dumps({"output": [{"scf": [{"time": t} for t in times]}]})
            return dict(benchmark.parse_scf(stdout, scf, "1", raw), measured=True, arm=arm)

        for invalid in ([], [.03, .03], [.0351], [float("nan")], [True]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                sample("candidate", invalid)
        report = dict(runs=[sample("candidate", [.0349]), sample("system", [.026])] * 3)
        with self.assertRaises(benchmark.PerformanceRegression):
            benchmark.check_scf_performance(report, report)
        report["runs"][0].pop("iteration_seconds")
        with self.assertRaisesRegex(ValueError, "incomplete JSON"):
            benchmark.check_scf_performance(report, None)

    def test_cli_prepare_submit_and_analyze_are_separate(self):
        args = self.args()
        env = dict(os.environ, SAI_SOFTWARE_ROOT=str(self.root))
        command = [sys.executable, str(benchmark.CONTROL)]
        subprocess.run(command + ["render", args.run_id, args.version, args.target,
                                  "--artifact", args.artifact, "--launcher", args.launcher,
                                  "--system-module", args.system_module, "--case", args.case],
                       env=env, check=True, capture_output=True, text=True)
        task = benchmark.task_dir(args.run_id)
        self.assertFalse((task / "job.id").exists())
        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        fake_sbatch = fake_bin / "sbatch"
        fake_sbatch.write_text("#!/bin/sh\nprintf '123;test-cluster\\n'\n")
        fake_sbatch.chmod(0o755)
        env["PATH"] = str(fake_bin) + os.pathsep + env["PATH"]
        submit = subprocess.run(command + ["submit", args.run_id], env=env,
                                check=True, capture_output=True, text=True)
        self.assertEqual(submit.stdout.strip(), "123")
        self.results(task)
        analysis = subprocess.run(command + ["analyze", args.run_id], env=env,
                                  check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(analysis.stdout)["wall_seconds"]["candidate_system_ratio"], 0.6)
        duplicate = subprocess.run(command + ["submit", args.run_id], env=env,
                                   check=False, capture_output=True, text=True)
        self.assertNotEqual(duplicate.returncode, 0)

    def test_verify_rejects_changed_pinned_launcher_and_artifact(self):
        for name in ("launcher", "artifact"):
            args = self.args(run_id=name)
            task = benchmark.prepare(args)
            path = Path(getattr(args, name))
            original = path.read_bytes()
            path.write_bytes(b"changed after prepare")
            with self.assertRaisesRegex(ValueError, "checksum mismatch|immutable delivery identity"):
                benchmark.verify(task)
            path.write_bytes(original)

    def test_cpu_case_on_gpu_requires_opt_in_and_records_actual_device(self):
        args = self.args()
        (self.case / "INPUT").write_text("INPUT_PARAMETERS\ncalculation scf\n")
        with self.assertRaises(ValueError):
            benchmark.prepare(args)
        args.allow_cpu_case_on_gpu = True
        args.system_module = benchmark.SYSTEM_MODULES[1]
        task = benchmark.prepare(args)
        request = self.results(task)
        self.assertEqual(request["case_device"], "cpu")
        self.assertEqual(request["ranks"], 2)
        for spec in request["runs"]:
            (task / "runs" / spec["id"] / "modules.log").write_text(
                benchmark.MPI_MODULE + "\n" + args.system_module + "\n")
        self.assertEqual(benchmark.analyze(task)["case_device"], "cpu")
        (task / "runs/m000-system/ldd.log").write_text("libtorch.so => not found\n")
        with self.assertRaisesRegex(ValueError, "loader"):
            benchmark.analyze(task)
        cpu_args = self.args("dsprhbm", run_id="wrong-device", allow_cpu_case_on_gpu=True)
        (self.case / "INPUT").write_text("INPUT_PARAMETERS\ndevice gpu\n")
        with self.assertRaises(ValueError):
            benchmark.prepare(cpu_args)

    def test_prepare_rejects_preexisting_scf_log_even_with_custom_output_path(self):
        args = self.args(scf_log="logs/scf.log")
        (self.case / "logs").mkdir()
        (self.case / "logs/scf.log").write_text("#SCF IS CONVERGED#\n!FINAL_ETOT_IS -1 eV\n")
        with self.assertRaisesRegex(ValueError, "fresh relative output"):
            benchmark.prepare(args)

    def test_packaged_cases_are_deferred_and_preserve_request_and_transform_hashes(self):
        (self.case / 'result.ref').write_text('etotref -4871.55886\n')
        for target, case, device in (("dsprhbm", "pw", "cpu"), ("8v100v0-avx512", "pw", "gpu"),
                                     ("8v100v0-avx512", "hse", "cpu"), ("8v100v0-avx512", "deepks", "cpu")):
            with self.subTest(target=target, case=case):
                args = self.args(target, run_id=target + case, case=None, packaged_case=case)
                (self.case / "INPUT").write_text("INPUT_PARAMETERS\ncalculation scf\nsuffix autotest\n" +
                                                ("device gpu\n" if case == "pw" else ""))
                with patch.object(benchmark.subprocess, "run", wraps=subprocess.run) as run:
                    task = benchmark.prepare(args)
                self.assertEqual([call.args[0][0] for call in run.call_args_list], ["bash"])
                self.assertFalse((task / "input").exists())
                before = checksum(task / "request.json")
                request = self.results(task)
                self.assertEqual(before, checksum(task / "request.json"))
                self.assertEqual(request["case_device"], device)
                self.assertIsNone(request["case_files"])
                metadata = json.loads((task / "results/input.json").read_text())
                self.assertEqual(metadata["case_device"], device)
                self.assertEqual(metadata["case_files"]["INPUT"], checksum(task / "input/INPUT"))
                self.assertEqual(benchmark.analyze(task)["benchmark_case"], case)
                if target == "dsprhbm":
                    self.assertNotEqual(metadata["source_files"]["INPUT"], metadata["case_files"]["INPUT"])
                if case != "pw":
                    self.assertTrue(request["allow_cpu_case_on_gpu"])

    def test_verify_evidence_is_read_only_and_independent_of_import_location(self):
        task = benchmark.prepare(self.args())
        request = self.results(task)
        evidence = benchmark.analyze(task)
        before = {str(p): checksum(p) for p in task.rglob("*") if p.is_file()}
        with patch.object(benchmark, "CONTROL", self.root / "another-controller.py"):
            self.assertEqual(benchmark.verify_evidence(task, request), evidence)
        self.assertEqual(before, {str(p): checksum(p) for p in task.rglob("*") if p.is_file()})

    def test_monitor_attaches_proof_then_revokes_it_on_failed_raw_evidence(self):
        args = self.args(case=None, packaged_case="pw")
        task = benchmark.prepare(args)
        request = self.results(task)
        monitor = argparse.Namespace(run_id=args.run_id, timeout=1, interval=0)

        def scheduler(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0 if argv[0] == "sacct" else 1,
                                               "123|COMPLETED|0:0|\n" if argv[0] == "sacct" else "", "")
        with patch.object(benchmark.subprocess, "run", side_effect=scheduler):
            self.assertEqual(benchmark.monitor(monitor), 0)
        sidecar = Path(request["artifact"]).with_suffix(".json")
        manifest = json.loads(sidecar.read_text())
        proof = manifest["benchmark_pw"]
        self.assertEqual(proof["run_id"], "benchmark-" + args.run_id)
        self.assertEqual(proof["evidence_sha256"], checksum(task / "results/evidence.json"))
        self.assertTrue(json.loads((task / "results/status.json").read_text())["verified"])
        manifest["benchmark_hse"] = {"run_id": "another-case", "verified": True}
        benchmark.dump(sidecar, manifest)
        (task / "runs/m000-system/wall-seconds.txt").write_text("NaN")
        with patch.object(benchmark.subprocess, "run", side_effect=scheduler), self.assertRaises(ValueError):
            benchmark.monitor(monitor)
        manifest = json.loads(sidecar.read_text())
        self.assertNotIn("benchmark_pw", manifest)
        self.assertIn("benchmark_hse", manifest)
        self.assertFalse(json.loads((task / "results/status.json").read_text())["verified"])

    def test_monitor_rejects_failed_scheduler_and_missing_case_metadata(self):
        task = benchmark.prepare(self.args(case=None, packaged_case="pw"))
        self.results(task)
        args = argparse.Namespace(run_id="comparison", timeout=1, interval=0)
        failure = [subprocess.CompletedProcess([], 1, "", ""),
                   subprocess.CompletedProcess([], 0, "123|FAILED|1:0|\n", "")]
        with patch.object(benchmark.subprocess, "run", side_effect=failure):
            self.assertEqual(benchmark.monitor(args), 1)
        self.assertFalse(json.loads((task / "results/status.json").read_text())["verified"])
        (task / "results/input.json").unlink()
        with self.assertRaises((ValueError, OSError)):
            benchmark.analyze(task)


if __name__ == "__main__":
    unittest.main()
