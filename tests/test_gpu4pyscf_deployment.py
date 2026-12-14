"""Exercise the GPU4PySCF handoff offline, including actual offset extraction."""
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RECIPE = Path(__file__).resolve().parents[1] / "deployment/gpu4pyscf-1.9.1"


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.admin = self.root / "admin"
        self.stage = self.root / "trial"
        self.source = self.root / "export/opt/apps/gpu4pyscf/1.9.1"
        (self.source / "bin").mkdir(parents=True)
        launcher = self.source / "bin/gpu4pyscf-python"
        launcher.write_bytes(b"fixture")
        launcher.chmod(0o755)
        for parent in (launcher.parent, self.source):
            parent.chmod(0o755)
        (self.root / "files.sha256").write_text(
            sha256(launcher.read_bytes()).hexdigest() + "  ./bin/gpu4pyscf-python\n")
        self.sif = self.root / "gpu4pyscf.sif"
        self.sif.write_bytes(bytes(32768))

    def prepare(self):
        (self.root / "sif.txt").write_text(
            f"1 |1 |NONE |32768-{self.sif.stat().st_size} |FS (Squashfs/*System/amd64)\n")
        (self.root / "artifact.sha256").write_text("".join(
            f"{sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
            for p in (self.sif, self.root / "files.sha256")))
        subprocess.run([sys.executable, "-B", RECIPE / "prepare.py", "1", "2", self.admin],
                       cwd=self.root, check=True)
        spec = importlib.util.spec_from_file_location("g4installer", self.admin / "install.py")
        self.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.installer)
        self.lock = self.admin / "release.json"

    def install(self, action, root):
        with patch.object(sys, "argv", ["install.py", action, "--root", str(root)]), \
                patch.object(self.installer, "SITE_FILES", ()):
            self.installer.main()

    @unittest.skipUnless(shutil.which("mksquashfs") and Path("/usr/bin/unsquashfs").exists(),
                         "squashfs-tools required")
    def test_private_extraction_and_conflict(self):
        filesystem = self.root / "payload"
        subprocess.run(["mksquashfs", self.root / "export", filesystem,
                        "-processors", "1", "-noappend", "-quiet"], check=True)
        with self.sif.open("ab") as stream:
            stream.write(filesystem.read_bytes())
        self.prepare()
        self.install("check", self.stage)
        self.assertFalse(self.stage.exists())
        for action in ("install", "verify", "install"):
            self.install(action, self.stage)
        prefix = self.stage / "opt/apps/gpu4pyscf/1.9.1"
        module = self.stage / "opt/modules/modulefiles/apps/gpu4pyscf/1.9.1.lua"
        self.assertIn(str(prefix), module.read_text())
        launcher = prefix / "bin/gpu4pyscf-python"
        launcher.write_bytes(b"local change")
        with self.assertRaises(SystemExit):
            self.install("install", self.stage)
        self.assertEqual(launcher.read_bytes(), b"local change")

    def test_modified_package_cannot_install(self):
        self.prepare()
        (self.admin / self.sif.name).write_bytes(b"wrong image")
        with self.assertRaisesRegex(SystemExit, "gpu4pyscf.sif"):
            self.install("install", self.stage)
        self.assertFalse(self.stage.exists())

    def test_acceptance_requires_matching_jobs_and_payload(self):
        self.prepare()
        evidence = self.admin / "evidence"
        logs = evidence / "logs"
        logs.mkdir(parents=True)
        hashes = json.loads(self.lock.read_text())["sha256"]
        partitions = ["4V100", "16V100", "8V100V0", "8A100M40", "8A100M80"]
        with (evidence / "sacct.psv").open("w") as stream:
            stream.write("JobID|Partition|Account|State|ExitCode|AllocTRES|NodeList\n")
            for job, partition in enumerate(["16V100"] * 3 + partitions, 1):
                stream.write(f"{job}|{partition}|proj-sai-hpc-software|COMPLETED|0:0|gres/gpu=1|node\n")

        def receipt(job, lock):
            part = partitions[job - 4]
            grad = [[0.0] * 3] * 3
            data = dict(job=str(job), host="node", partition=part, runtime=12060, gpu_xc=1,
                        gpu=part, cc="80" if "A100" in part else "70", avx2=True, lock=lock,
                        water=dict(cpu=dict(mo="numpy", energy=-1, gradient=grad),
                                   gpu=dict(mo="cupy", energy=-1, gradient=grad), de=0, dg=0))
            (logs / f"result-{job}.json").write_text(json.dumps(data))
            (logs / f"water-{job}.log").write_text(
                f"verify PASS prefix {hashes['files.sha256']}\nRESULT {json.dumps(data)}\n"
                "MODULE_RESTORE_PASS\n")

        for job in range(4, 9):
            receipt(job, hashes)
        cmd = [sys.executable, "-B", self.admin / "qualify.py", self.admin]
        record = cmd + ["--record", "3", "4", "5", "6", "7", "8"]
        receipt(8, {**hashes, "gpu4pyscf.sif": "other"})
        self.assertNotEqual(subprocess.run(record, capture_output=True).returncode, 0)
        self.assertEqual(json.loads(self.lock.read_text())["accepted"], {})
        receipt(8, hashes)
        subprocess.run(record, check=True)
        subprocess.run(cmd, check=True)
        self.assertEqual(set(json.loads(self.lock.read_text())["accepted"]), set(partitions))
