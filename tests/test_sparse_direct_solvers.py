"""Filesystem-only checks for the sparse solver administrator installer."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SolverInstallerTests(unittest.TestCase):
    def setUp(self):
        self.runtime = ROOT / '.runtime'
        self.runtime.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=self.runtime, prefix='solver-install-test-')
        self.root = Path(self.temporary.name)
        spec = importlib.util.spec_from_file_location('solver_install', ROOT / 'deployment/sparse-direct-solvers/install.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        m = self.module
        m.CUDA_PREFIX, m.MKL_PREFIX = self.root / 'cuda', self.root / 'mkl'
        for name in ('libcudart.so.12', 'libcublas.so.12', 'libnvrtc.so.12', 'libnvrtc-builtins.so.12.9'):
            path = m.CUDA_PREFIX / 'lib64' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'dependency fixture')
        path = m.MKL_PREFIX / 'lib/libmkl_rt.so.2'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'dependency fixture')
        m.PREFIXES = {key: self.root / 'installed' / key for key in m.PREFIXES}
        m.MODULES = {key: self.root / 'modules' / key for key in m.MODULES}
        (self.root / 'modules').mkdir()
        self.cuda_module = self.root / 'modules/cuda-real'
        self.cuda_module.write_text('#%Module1.0\nsetenv ORIGINAL retained\n')
        m.MODULES['cudss'].symlink_to(self.cuda_module.name)
        m.MODULES['pypardiso'].write_text('#%Module1.0\nsetenv OTHER retained\n')
        self.package = self.root / 'prepared'
        for key in m.PREFIXES:
            tree = self.package / key
            (tree / 'lib').mkdir(parents=True)
            (tree / 'lib/version').write_bytes(key.encode())
            (tree / 'lib/link').symlink_to('version')
        self.release = {'schema': 1,
                        'sources': json.loads((m.PACKAGE / 'sources.json').read_text())['packages'],
                        'prefixes': {key: str(value) for key, value in m.PREFIXES.items()},
                        'files': {key: m.inventory(self.package / key) for key in m.PREFIXES}}
        (self.package / 'release.json').write_text(json.dumps(self.release))

    def tearDown(self):
        self.temporary.cleanup()
        try:
            self.runtime.rmdir()
        except OSError:
            pass

    def deploy(self):
        m = self.module
        m.preflight(self.package)
        for key, target in m.PREFIXES.items():
            m.publish(self.package / key, target, self.release['files'][key])
            m.configure_module(key)
        m.preflight(self.package, installed=True)

    def test_check_is_read_only_and_sources_are_pinned(self):
        before = self.module.inventory(self.root)
        self.module.preflight(self.package)
        self.assertEqual(self.module.inventory(self.root), before)
        self.release['sources']['mumps']['sha256'] = '0' * 64
        (self.package / 'release.json').write_text(json.dumps(self.release))
        with self.assertRaisesRegex(ValueError, 'sources'):
            self.module.preflight(self.package)

    def test_install_repeat_and_preserved_module(self):
        self.deploy()
        before = self.module.inventory(self.root)
        self.deploy()
        self.assertEqual(self.module.inventory(self.root), before)
        self.assertTrue(self.module.MODULES['cudss'].is_symlink())
        self.assertIn('setenv ORIGINAL retained\n', self.cuda_module.read_text())
        for target in self.module.PREFIXES.values():
            self.assertTrue((target / 'lib/link').is_symlink())

    def test_verify_without_payload_and_detect_tamper(self):
        self.deploy()
        for key in self.module.PREFIXES:
            shutil.rmtree(self.package / key)
        self.module.preflight(self.package, installed=True)
        (self.module.PREFIXES['mumps'] / 'lib/version').write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            self.module.preflight(self.package, installed=True)


if __name__ == '__main__':
    unittest.main()
