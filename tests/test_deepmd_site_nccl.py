import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


PACKAGE = Path(__file__).resolve().parents[1] / "deployment/deepmd-site-nccl"
LMOD = os.environ.get("LMOD_CMD") or shutil.which("lmod")


@unittest.skipUnless(shutil.which("cc") and shutil.which("readelf"), "requires cc and readelf")
class SiteNcclTest(unittest.TestCase):
    def setUp(self):
        # ld.so splits LD_PRELOAD on spaces and colons, even inside a path.
        # Keep ELF fixtures executable and independent of the runner's TMPDIR.
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.base = self.root / "deepmd-kit/3.2.0"
        self.base.parent.mkdir()
        self.base.write_bytes(b"#%Module1.0\r\nsetenv DEEPMD_ROOT /example\r\n")
        self.base.chmod(0o640)
        self.module = self.root / "deepmd-site-nccl/3.2.0"
        self.library = self.root / "libnccl.so.2"
        self.build(self.library)
        self.expected = hashlib.sha256(self.library.read_bytes()).hexdigest()

    @staticmethod
    def build(path, name="libnccl.so.2"):
        subprocess.run(["cc", "-x", "c", "-", "-shared", "-fPIC", "-Wl,-soname," + name,
                        "-o", path], input="int fixture(void) {return 0;}", text=True, check=True)

    def run_tool(self, *args, fail=False):
        proc = subprocess.run([sys.executable, "-B", PACKAGE / "install.py", "--module-root", self.root,
                               "--library", self.library, "--sha256", self.expected, *args],
                              text=True, capture_output=True)
        self.assertEqual(proc.returncode, 1 if fail else 0, proc.stdout + proc.stderr)

    def test_lifecycle(self):
        before = self.base.stat()
        saved = self.base.read_bytes()
        self.run_tool()
        self.assertFalse(self.module.parent.exists())
        self.run_tool("--verify", fail=True)
        self.run_tool("--install")
        first = self.module.stat()
        self.assertEqual(stat.S_IMODE(first.st_mode), 0o644)
        self.run_tool("--install")
        self.run_tool("--verify")
        self.assertEqual(first.st_ino, self.module.stat().st_ino)
        self.library.unlink()
        self.run_tool("--verify", fail=True)
        self.run_tool("--rollback")
        self.run_tool("--rollback")
        self.assertFalse(self.module.exists())
        self.assertEqual(self.base.read_bytes(), saved)
        after = self.base.stat()
        self.assertEqual((after.st_ino, after.st_uid, after.st_gid, after.st_mode),
                         (before.st_ino, before.st_uid, before.st_gid, before.st_mode))

    def test_conflicts(self):
        self.run_tool("--install")
        edited = self.module.read_bytes() + b"# site change\n"
        self.module.write_bytes(edited)
        self.run_tool("--install", fail=True)
        self.run_tool("--rollback", fail=True)
        self.assertEqual(self.module.read_bytes(), edited)
        self.module.unlink()
        self.module.symlink_to(self.base)
        self.run_tool("--install", fail=True)
        self.run_tool("--rollback", fail=True)
        self.assertTrue(self.module.is_symlink())

    def test_unapproved_binary(self):
        self.build(self.library, "libexample.so")
        self.run_tool("--install", fail=True)
        self.expected = hashlib.sha256(self.library.read_bytes()).hexdigest()
        self.run_tool("--install", fail=True)
        self.assertFalse(self.module.exists())

    def test_mapping_must_match_the_pinned_file(self):
        bundled = self.root / "bundled" / self.library.name
        bundled.parent.mkdir()
        shutil.copyfile(self.library, bundled)
        renamed = self.root / "renamed.so"
        self.library.rename(renamed)
        self.library.symlink_to(renamed.name)
        duplicate = self.root / "duplicate.so"
        shutil.copyfile(renamed, duplicate)
        unrelated = self.root / "libnccl.so.unrelated"
        self.build(unrelated, "libexample.so")
        for preload, status in [(self.library, 0), (bundled, 1), ("", 1),
                                (f"{self.library}:{bundled}", 1), (renamed, 0),
                                (f"{renamed}:{duplicate}", 1), (f"{renamed}:{unrelated}", 0)]:
            with self.subTest(preload=preload):
                run = subprocess.run([sys.executable, "-B", PACKAGE / "probe.py",
                                      "--library", self.library, "--sha256", self.expected],
                                     env=dict(os.environ, LD_PRELOAD=str(preload)),
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, status, run.stderr)
                if status:
                    self.assertIn("only mapped NCCL", run.stderr)

    def test_ib_requires_real_channel_evidence(self):
        for line, status in [("Channel 00 : 0 -> 1 via NET/IB/0", 0),
                             ("NET/IB : Using network IB", 1), ("via NET/Socket/0", 1)]:
            run = subprocess.run([sys.executable, "-B", "-c",
                                  "import sys, probe; probe.require_ib(sys.argv[1])", line],
                                 cwd=PACKAGE, text=True, capture_output=True)
            self.assertEqual(run.returncode, status, run.stderr)
            if status:
                self.assertIn("no NCCL channel", run.stderr)

    @unittest.skipUnless(LMOD, "requires Lmod")
    def test_module_lifecycle(self):
        # Lmod requires world-readable base modules when running as root.
        self.base.chmod(0o644)
        self.run_tool("--install")
        prior = self.root / "libexample.so"
        self.build(prior, prior.name)
        env = dict(HOME=str(self.root), MODULEPATH=str(self.root), LMOD_CMD=LMOD, LMOD_ALLOW_TCL_MFILES="yes",
                   PATH=os.environ["PATH"], LMOD_IGNORE_CACHE="yes", LMOD_CACHED_LOADS="no",
                   LD_PRELOAD=str(prior), SITE=str(self.library), PRIOR=str(prior))
        shell = r"""
set -e
module() {
    eval "$("$LMOD_CMD" bash "$@")"
}
if module load deepmd-site-nccl/3.2.0; then exit 10; fi
module load deepmd-kit/3.2.0
module load deepmd-site-nccl/3.2.0
test "$LD_PRELOAD" = "$SITE:$PRIOR"
module unload deepmd-site-nccl/3.2.0
test "$LD_PRELOAD" = "$PRIOR"
test "$DEEPMD_ROOT" = /example
unset LD_PRELOAD
module load deepmd-site-nccl/3.2.0
test "$LD_PRELOAD" = "$SITE"
module unload deepmd-site-nccl/3.2.0
test -z "${LD_PRELOAD+x}"
export LD_PRELOAD="$SITE $PRIOR"
if module load deepmd-site-nccl/3.2.0; then exit 11; fi
test "$LD_PRELOAD" = "$SITE $PRIOR"
export LD_PRELOAD="$PRIOR"
cp "$PRIOR" "$SITE"
if module load deepmd-site-nccl/3.2.0; then exit 12; fi
test "$LD_PRELOAD" = "$PRIOR"
"""
        run = subprocess.run(["bash", "--noprofile", "--norc", "-c", shell], env=env,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
