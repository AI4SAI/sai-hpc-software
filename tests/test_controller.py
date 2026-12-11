import argparse
from contextlib import redirect_stdout
import errno
import io
import json
import os
import importlib.util
from pathlib import Path
import subprocess
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
import remote_controller as policy
import software_controller as controller
import runtime_controller as runtime
import source_cache as cache
from release_contract import make_identity
from delivery_layout import artifact_path, catalog_dir

def runtime_identity(args, root):
    args.identity = make_identity("abacus", "development", "develop", "a" * 40,
                                  args.version, "b" * 64, args.target)
    args.artifact = str(artifact_path(root, args.identity, "build"))
    return args

class PolicyTests(unittest.TestCase):
    def test_build_scratch_does_not_inherit_project_acl_or_setgid(self):
        # Real Linux default ACL. Use the current UID so the fixture also works
        # when the test runner itself has only one mapped UID.
        acl = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *entry) for entry in (
            (1, 7, 0xffffffff), (2, 7, os.getuid()), (4, 5, 0xffffffff),
            (16, 7, 0xffffffff), (32, 0, 0xffffffff)))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            try:
                os.setxattr(root, 'system.posix_acl_default', acl)
            except OSError as error:
                if error.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                    self.skipTest('test filesystem does not support POSIX ACLs')
                raise
            root.chmod(0o2770)
            with patch.object(controller, 'ROOT', root):
                task = controller.init(argparse.Namespace(software='gpumd', run_id='acl-build'))
            for name in ('runtime', 'apptainer-cache'):
                scratch = task / name
                self.assertEqual(scratch.stat().st_mode & 0o7777, 0o700)
                self.assertFalse(any(x.startswith('system.posix_acl_') for x in os.listxattr(scratch)))
                seed = scratch / 'overlay-seed'
                seed.mkdir()
                self.assertFalse(seed.stat().st_mode & 0o2000)
                self.assertFalse(any(x.startswith('system.posix_acl_') for x in os.listxattr(seed)))
            for shared in (root, task / 'input', task / 'results'):
                self.assertEqual(os.getxattr(shared, 'system.posix_acl_default'), acl)

    def test_no_writable_host_binds_or_whole_opt(self):
        argv = policy.container_command("/home/u/base.sif", ["/bin/bash"],
                                        overlay="/home/u/work.ext3", control="/home/u/control",
                                        repository="/home/u/cache")
        binds = [argv[i + 1] for i, x in enumerate(argv) if x == "--bind"]
        self.assertTrue(all(x.endswith(":ro") for x in binds))
        self.assertIn("/opt/devtools:/opt/devtools:ro", binds)
        self.assertIn("/sbin:/sbin:ro", binds)
        self.assertFalse(any(x.startswith("/opt:") for x in binds))
        self.assertIn("none", argv)
        self.assertNotIn("--writable", argv)
        self.assertNotIn("--writable-tmpfs", argv)

    def test_system_tool_directories_preserve_alternatives_and_image_configuration(self):
        argv = policy.container_command("/home/u/base.sif", ["/bin/sh"],
            extra_binds=(("/etc/alternatives", "/etc/alternatives"), ("/usr/bin", "/bin")))
        binds = [argv[i + 1] for i, value in enumerate(argv) if value == "--bind"]
        for binding in ("/usr:/usr:ro", "/usr/bin:/bin:ro", "/sbin:/sbin:ro",
                        "/lib:/lib:ro", "/lib64:/lib64:ro", "/etc/alternatives:/etc/alternatives:ro"):
            self.assertEqual(binds.count(binding), 1, binding)
        destinations = [binding.split(":")[1] for binding in binds]
        for private in ("/etc", "/opt", "/opt/apps", "/home", "/tmp", "/workspace"):
            self.assertNotIn(private, destinations)
        # Tools are made available as directories, never per-command mounts.
        self.assertNotIn("/usr/bin/awk", destinations)
        self.assertNotIn("/bin/sh", destinations)

    def test_identifiers(self):
        for value in (".", "..", "../x", "a/b", "x\n#SBATCH", "x;touch", "-evil", ""):
            with self.assertRaises(ValueError):
                policy.safe_name(value)

    def test_precise_v100_profiles(self):
        self.assertEqual(policy.TARGETS["4v100-avx512"]["partition"], "4V100")
        self.assertEqual(policy.TARGETS["4v100-avx512"]["cpu_arch"], "znver4")
        self.assertEqual(policy.TARGETS["16v100-avx2"]["partition"], "16V100")
        self.assertEqual(policy.TARGETS["16v100-avx2"]["cpu_arch"], "znver3")
        self.assertEqual(policy.TARGETS["16v100-avx2"]["qos"], "flood-1o2gpu")
        self.assertEqual(policy.TARGETS["a100"]["qos"], "rush-1o2gpu")
        self.assertEqual(policy.TARGETS["dsprhbm"]["partition"], "DSPRHBM")
        self.assertEqual(policy.TARGETS["dsprhbm"]["qos"], "rush-cpu")
        self.assertEqual(policy.TARGETS["dsprhbm"]["cpu_arch"], "x86-64-v4")
        self.assertNotIn("v100", policy.TARGETS)
        self.assertNotIn("cpu-misc", policy.TARGETS)
        skylake = policy.TARGETS["8v100v0-avx512"]
        self.assertEqual(skylake["partition"], "8V100V0")
        self.assertEqual(skylake["cpu_arch"], "skylake-avx512")
        self.assertEqual(skylake["dependency_isa"], "avx2")
        self.assertEqual(skylake["build_jobs"], 6)

    def test_job_is_single_file_build(self):
        args = argparse.Namespace(software="abacus", run_id="test-1", sha="a" * 40,
                                  version="develop-aaaa", target="dsprhbm",
                                  jobs=8, minutes=60, overlay_mb=8192,
                                  track="development", source_ref="develop")
        with patch.object(controller, "ROOT", Path("/home/test/sai-hpc-software")):
            script = controller.render_job(args)
        self.assertNotIn("--sandbox", script)
        self.assertNotIn("rm -rf", script)
        self.assertNotRegex(script.replace(str(ROOT), "/home/test/repository"), r"(?:^|[= :])/tmp(?:/|$)")
        self.assertNotIn("--gpus-per-node=0", script)
        self.assertIn("--fakeroot --sparse", script)
        self.assertIn("--cpus-per-task=8", script)
        self.assertIn("container_entry.sh verify", script)
        self.assertIn("--env SLURM_JOB_PARTITION=DSPRHBM", script)
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)
        args.target = "16v100-avx2"
        with patch.object(controller, "ROOT", Path("/home/test/sai-hpc-software")):
            gpu_script = controller.render_job(args)
        self.assertNotIn("#SBATCH --cpus-per-task", gpu_script)
        self.assertNotIn("#SBATCH --mem", gpu_script)
        self.assertIn("#SBATCH --gpus-per-node=1", gpu_script)
        self.assertIn("--env SLURM_JOB_PARTITION=16V100", gpu_script)
        job_name = lambda text: next(line for line in text.splitlines() if line.startswith('#SBATCH --job-name='))
        self.assertNotEqual(job_name(script), job_name(gpu_script))
        self.assertIn('#SBATCH --dependency=singleton', gpu_script)
        args.resume_run = "old-run"
        args.resume_overlay_sha256 = "c" * 64
        with patch.object(controller, "ROOT", Path("/home/test/sai-hpc-software")):
            repack = controller.render_job(args)
        self.assertNotIn("overlay create", repack)
        self.assertNotIn("container_entry.sh build", repack)
        self.assertIn("container_entry.sh metadata", repack)
        self.assertIn("cp --sparse=always --reflink=auto", repack)
        self.assertIn("sha256sum --check --status", repack)
        self.assertNotIn("mv --", repack)

    def test_multinode_runtime_uses_host_mpi_and_runtime_network(self):
        args = argparse.Namespace(run_id="runtime-test", version="develop-aaaa",
                                  target="16v100-avx2", nodes=2,
                                  gpus_per_node=1, minutes=30)
        runtime_identity(args, Path("/home/test/sai-hpc-software"))
        with patch.object(runtime, "ROOT", Path("/home/test/sai-hpc-software")):
            script = runtime.render_job(args)
        self.assertIn("#SBATCH --partition=16V100", script)
        self.assertIn("#SBATCH --nodes=2", script)
        self.assertIn("#SBATCH --ntasks=2", script)
        self.assertIn("export USER=${SLURM_JOB_USER:?}\nexport LOGNAME=$USER", script)
        self.assertIn('export LD_LIBRARY_PATH="" LD_PRELOAD=""', script)
        self.assertIn("/mpi-runtime", script)
        self.assertLess(script.index("command -v apptainer >/dev/null"),
                        script.index("apptainer exec --cleanenv"))
        self.assertIn("mpirun -np 2", script)
        self.assertIn('--map-by "$MAP_OPT" --report-bindings "$launcher"', script)
        self.assertIn("MULTINODE_CONTAINER_MPI_VERIFIED", script)
        self.assertIn('export SAI_ABACUS_IMAGE="$image"', script)
        self.assertIn("$6 !~ /-avx2$/", script)
        self.assertNotIn("--network none", script)
        self.assertNotIn("--containall", script)
        self.assertNotRegex(script, r"--bind /opt:/opt")
        self.assertNotRegex(script.replace(str(ROOT), "/home/test/repository"), r"(?:^|[= :])/tmp(?:/|$)")
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)

        args.nodes = 3
        with patch.object(runtime, "ROOT", Path("/home/test/sai-hpc-software")):
            with self.assertRaises(ValueError):
                runtime.render_job(args)

        launcher = (ROOT / "controller/abacus_runtime.sh").read_text()
        self.assertIn("apptainer exec", launcher)
        self.assertIn("--nv", launcher)
        self.assertIn('delivery_layout.py" runtime', launcher)
        self.assertIn('--bind "$host_tmp:$host_tmp:rw"', launcher)
        self.assertIn('TMPDIR=$host_tmp', launcher)
        self.assertIn('rmdir -- "$job_runtime"', launcher)
        self.assertNotIn("--network none", launcher)
        self.assertNotIn("--containall", launcher)
        self.assertNotRegex(launcher, r"--bind [\"']?/opt:/opt")
        self.assertIn("4V100) target=4v100-avx512", launcher)
        self.assertIn("16V100) target=16v100-avx2", launcher)
        self.assertIn('[[ "$name" != OMPI_ARGV && "$name" != OMPI_COMMAND ]] || continue', launcher)

    def test_multinode_runtime_accepts_cpu_partition(self):
        args = argparse.Namespace(run_id="runtime-test", version="develop-aaaa",
                                  target="dsprhbm", nodes=2, gpus_per_node=0,
                                  ranks_per_node=8, cpus_per_task=2, minutes=30)
        runtime_identity(args, Path("/home/test/sai-hpc-software"))
        with patch.object(runtime, "ROOT", Path("/home/test/sai-hpc-software")):
            script = runtime.render_job(args)
        self.assertIn("#SBATCH --partition=DSPRHBM", script)
        self.assertIn("#SBATCH --nodes=2", script)
        self.assertIn("#SBATCH --ntasks=16", script)
        self.assertIn("#SBATCH --ntasks-per-node=8", script)
        self.assertIn("#SBATCH --cpus-per-task=2", script)
        self.assertNotIn("#SBATCH --gpus-per-node", script)
        self.assertNotIn("nvidia-smi", script)
        self.assertLess(script.index('export SLURM_EXPORT_ENV=ALL'),
                        script.index('srun --mpi=none --cpu-bind=cores'))
        self.assertIn('mask=$(hwloc-bind --get)', script)
        self.assertIn('cores=$(hwloc-calc --intersect core "$mask")', script)
        self.assertIn('"$SLURM_PROCID" "$(hostname -s)" "$cores"', script)
        self.assertIn('> "$TMPDIR/cpu.rankfile"', script)
        self.assertIn('export MAP_OPT="rankfile:file=$TMPDIR/cpu.rankfile"', script)
        self.assertIn("sed -i", script)
        self.assertIn('mpirun -np 16 --map-by "$MAP_OPT" --report-bindings "$launcher"', script)
        self.assertIn("$6 !~ /-avx512$/", script)
        self.assertIn("MULTINODE_CONTAINER_MPI_VERIFIED", script)
        self.assertNotRegex(script, r"--bind /opt:/opt")
        self.assertNotRegex(script.replace(str(ROOT), "/home/test/repository"), r"(?:^|[= :])/tmp(?:/|$)")
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)

        args.cpus_per_task = 16
        with patch.object(runtime, "ROOT", Path("/home/test/sai-hpc-software")):
            with self.assertRaises(ValueError):
                runtime.render_job(args)

    def test_runtime_monitor_tolerates_completed_job_missing_from_squeue(self):
        self.assertIn("check=False", (ROOT / "controller/runtime_controller.py").read_text())
        self.assertIn("sacct", (ROOT / "controller/runtime_controller.py").read_text())

    def test_runtime_pins_the_requesting_build_artifact(self):
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            root = Path(directory)
            build_run = "build-run"
            identity = make_identity("abacus", "development", "develop", "a" * 40, "v1", "b" * 64, "16v100-avx2")
            artifact = artifact_path(root, identity, build_run)
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"sif")
            sidecar = artifact.with_suffix(".json")
            sidecar.write_text(json.dumps({
                "identity": identity, "software": "abacus", "source_sha": "a" * 40,
                "recipe_sha256": "b" * 64, "contract_schema": controller.CONTRACT_SCHEMA,
                "build_verified": True,
                "verified": True,
                "artifact": str(artifact),
                "version": "v1",
                "target": "16v100-avx2",
                "sha256": cache.checksum(artifact),
            }))
            build_task = root / "runs" / build_run
            build_task.mkdir(parents=True)
            (build_task / "request.json").write_text(sidecar.read_text())
            (build_task / "artifact.path").write_text(str(artifact) + "\n")
            with patch.object(runtime, "ROOT", root):
                self.assertEqual(
                    runtime.build_artifact(build_run, "v1", "16v100-avx2"), artifact)
                (build_task / "artifact.path").write_text(
                    str(artifact.parent / "another-run.sif") + "\n")
                with self.assertRaises(ValueError):
                    runtime.build_artifact(build_run, "v1", "16v100-avx2")

    def test_publish_creates_current_image_and_module(self):
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            root = Path(directory)
            control = root / "controller/reviewed/run"
            control.mkdir(parents=True)
            launcher = control / "abacus"
            launcher.write_text("#!/bin/bash\n")
            identity = make_identity("abacus", "development", "develop", "a" * 40, "v1", "b" * 64, "4v100-avx512")
            target = catalog_dir(root, identity)
            target.mkdir(parents=True)
            artifact = target / "run.sif"
            artifact.write_bytes(b"sif")
            request = {"controller": str(control), "version": "v1", "target": "4v100-avx512",
                       "software": "abacus", "sha": "a" * 40, "recipe_sha256": "b" * 64, "identity": identity}
            manifest = dict(request, sha256=cache.checksum(artifact), contract_schema=controller.CONTRACT_SCHEMA)
            # Publication mechanics are separate from the fail-closed gate,
            # exercised with complete evidence in test_publication.py.
            with patch.object(controller, "ROOT", root), patch.object(controller, "CONTROL", control), \
                    patch.object(controller, "validate_candidate"), \
                    patch("export_native.export_delivery", return_value={"fixture": "export gate"}), \
                    patch.object(controller, "recipe_fingerprint", return_value="b" * 64), \
                    patch.object(controller, "required_acceptance", return_value=()):
                controller.publish_runtime_entry(request, artifact, manifest)
            self.assertEqual((target / "current.sif").resolve(), artifact)
            module = root / "modulefiles/apps/abacus/development" / identity["build_id"]
            self.assertIn('current.module', module.read_text())
            self.assertIn(str(control), Path(manifest['module_fragment']).read_text())
            self.assertEqual(manifest["runtime_launcher_sha256"], cache.checksum(launcher))

    def test_catalog_rejects_artifact_without_build_provenance(self):
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            root = Path(directory)
            folder = root / "containers/software/abacus/v1/dsprhbm"
            folder.mkdir(parents=True)
            image = folder / "run.sif"
            image.write_bytes(b"test image data")
            data = {"verified": True, "published": True, "build_verified": True,
                    "contract_schema": controller.CONTRACT_SCHEMA, "recipe_sha256": "b" * 64,
                    "software": "abacus", "version": "v1", "source_sha": "a" * 40, "target": "dsprhbm",
                    "artifact": str(image), "sha256": cache.checksum(image)}
            image.with_suffix(".json").write_text(json.dumps(data))
            args = argparse.Namespace(software="abacus", version="v1", target="dsprhbm", sha="a" * 40,
                                      track="development", source_ref="develop")
            first = io.StringIO()
            with patch.object(controller, "ROOT", root), redirect_stdout(first), \
                    patch.object(controller, "recipe_fingerprint", return_value="b" * 64), \
                    patch.object(controller, "validate_acceptance"):
                controller.lookup(args)
            self.assertEqual(json.loads(first.getvalue()), {})
            image.write_bytes(b"changed")
            second = io.StringIO()
            with patch.object(controller, "ROOT", root), redirect_stdout(second), \
                    patch.object(controller, "recipe_fingerprint", return_value="b" * 64), \
                    patch.object(controller, "validate_acceptance"):
                controller.lookup(args)
            self.assertEqual(json.loads(second.getvalue()), {})

class CacheTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        cache.git(self.repo, "init")
        cache.git(self.repo, "config", "user.email", "test@example.invalid")
        cache.git(self.repo, "config", "user.name", "Test")
        self.first = self.commit("first")

    def commit(self, value):
        (self.repo / "code").write_text(value)
        cache.git(self.repo, "add", "code")
        cache.git(self.repo, "commit", "-m", value)
        return cache.git(self.repo, "rev-parse", "HEAD")

    def test_full_then_incremental_preserves_sha(self):
        store = self.root / "cache.git"
        m = cache.pack(self.repo, self.first, self.root / "full")
        self.assertEqual(len(m["parts"]), 8)
        self.assertEqual(cache.receive(store, self.root / "full"), self.first)
        second = self.commit("next")
        delta = cache.pack(self.repo, second, self.root / "delta", self.first)
        self.assertEqual(delta["base"], self.first)
        self.assertEqual(cache.receive(store, self.root / "delta"), second)
        self.assertEqual(cache.git(store, "show", second + ":code"), "next")
        self.assertTrue(cache.complete(store, second))
        self.assertIn(second, cache.inventory(store)["cache_shas"])
        self.assertFalse((store / "code").exists())

    def test_new_project_cache_reuses_legacy_history_without_alternates(self):
        legacy, project = self.root / 'legacy.git', self.root / 'project.git'
        cache.pack(self.repo, self.first, self.root / 'legacy-upload')
        cache.receive(legacy, self.root / 'legacy-upload')
        refs = cache.git(legacy, 'show-ref')
        self.assertEqual(cache.seed(project, legacy), {'seeded': [self.first]})
        self.assertEqual(cache.seed(project, legacy), {'seeded': []})
        self.assertEqual(cache.git(legacy, 'show-ref'), refs)
        legacy.rename(self.root / 'legacy-unavailable.git')
        self.assertFalse((project / 'objects/info/alternates').exists())
        self.assertTrue(cache.complete(project, self.first))
        second = self.commit('new daily source')
        cache.pack(self.repo, second, self.root / 'daily-delta', self.first)
        self.assertEqual(cache.receive(project, self.root / 'daily-delta'), second)
        self.assertEqual(cache.git(project, 'show', second + ':code'), 'new daily source')

    def test_requested_release_remains_visible_after_newer_branch_tips(self):
        cache.git(self.repo, "update-ref", "refs/cache/" + self.first, self.first)
        for index in range(13):
            date = "2030-01-%02dT12:00:00+00:00" % (index + 1)
            subprocess.run(["git", "-C", str(self.repo), "commit", "--allow-empty", "-m", str(index)],
                           env=dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date),
                           check=True, capture_output=True)
            tip = cache.git(self.repo, "rev-parse", "HEAD")
            cache.git(self.repo, "update-ref", "refs/cache/" + tip, tip)
        self.assertNotIn(self.first, cache.inventory(self.repo)["cache_shas"])
        requested = cache.inventory(self.repo, self.first)["cache_shas"]
        self.assertIn(self.first, requested)
        self.assertEqual(len(requested), len(set(requested)))

    def test_requested_source_must_be_valid_present_and_complete(self):
        self.assertEqual(cache.inventory(self.root / "absent", self.first), {"cache_shas": []})
        self.assertNotIn("a" * 40, cache.inventory(self.repo, "a" * 40)["cache_shas"])
        invalid = self.root / "broken-commit"
        invalid.write_text("tree " + "b" * 40 + "\nauthor Test <test@example.invalid> 0 +0000\n"
                           "committer Test <test@example.invalid> 0 +0000\n\nincomplete tree\n")
        broken = cache.git(self.repo, "hash-object", "-t", "commit", "-w", str(invalid))
        self.assertNotIn(broken, cache.inventory(self.repo, broken)["cache_shas"])
        with self.assertRaises(ValueError):
            cache.inventory(self.repo, "../not-a-sha")

    def test_release_delta_uses_ancestor_of_divergent_cached_develop_tip(self):
        store = self.root / 'cache.git'
        develop = self.commit('develop only')
        cache.pack(self.repo, develop, self.root / 'develop')
        cache.receive(store, self.root / 'develop')
        cache.git(self.repo, 'checkout', '--detach', self.first)
        release = self.commit('release update')
        tips = cache.inventory(store, release)['cache_shas']
        self.assertEqual(tips, [develop])
        self.assertEqual(cache.select_base(self.repo, release, tips), self.first)
        cache.pack(self.repo, release, self.root / 'release',
                   cache.select_base(self.repo, release, tips))
        self.assertEqual(cache.receive(store, self.root / 'release'), release)
        self.assertTrue(cache.complete(store, develop))
        self.assertTrue(cache.complete(store, release))
        self.assertEqual(cache.git(store, 'show', release + ':code'), 'release update')

    def test_corruption_and_path_injection(self):
        import json
        target = self.root / "pack"
        cache.pack(self.repo, self.first, target)
        (target / "source.part.00").write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            cache.assemble(target)
        other = self.root / "other"
        m = cache.pack(self.repo, self.first, other)
        m["parts"][0]["name"] = "../secret"
        (other / "manifest.json").write_text(json.dumps(m))
        with self.assertRaises(ValueError):
            cache.assemble(other)

    def test_missing_delta_base_rejected(self):
        second = self.commit("second")
        cache.pack(self.repo, second, self.root / "delta", self.first)
        with self.assertRaises(subprocess.CalledProcessError):
            cache.receive(self.root / "empty.git", self.root / "delta")

if __name__ == "__main__":
    unittest.main()
