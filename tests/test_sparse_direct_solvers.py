"""Filesystem-only checks for the sparse solver administrator installer."""
import importlib.util
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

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
        record = self.package / 'mumps/share/sai/BUILD-INFO.txt'
        record.parent.mkdir(parents=True)
        record.write_text('MUMPS fixture: CPU MPI/OpenMP, MKL LP64; no numerical acceptance.\n')
        # TemporaryDirectory starts at 0700; model a shared, readable installation.
        for path in [self.root, *self.root.rglob('*')]:
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() else 0o644)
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

    def run_mode(self, mode):
        with patch.object(sys, 'argv', ['install.py', '--' + mode, '--package', str(self.package)]):
            self.module.main()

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

    def test_mumps_static_record_and_module_help(self):
        self.deploy()
        record = self.module.PREFIXES['mumps'] / 'share/sai/BUILD-INFO.txt'
        self.assertTrue(record.is_file())
        text = self.module.MODULES['mumps'].read_text()
        descriptions = [line for line in text.splitlines() if line.startswith('module-whatis ')]
        self.assertEqual(len(descriptions), 1)
        for required in ('MUMPS 5.9.2', 'Features:', 'CPU MPI/OpenMP', 'MKL LP64'):
            self.assertIn(required, descriptions[0])
        self.assertIn('proc ModulesHelp', text)
        self.assertIn(str(record), text)
        # An older package cannot publish help pointing to an absent record,
        # even if its remaining files match its own manifest exactly.
        del self.release['files']['mumps']['share/sai/BUILD-INFO.txt']
        (self.package / 'mumps/share/sai/BUILD-INFO.txt').unlink()
        record.unlink()
        (self.package / 'release.json').write_text(json.dumps(self.release))
        for mode in ('check', 'install', 'verify'):
            error = io.StringIO()
            with self.subTest(mode=mode), redirect_stderr(error):
                with self.assertRaises(SystemExit) as raised:
                    self.run_mode(mode)
            self.assertEqual(raised.exception.code, 1)
            self.assertIn('Missing MUMPS static build record', error.getvalue())

    def test_cli_check_install_verify_and_repeat(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.run_mode('check')
            self.assertFalse((self.root / 'installed').exists())
            self.run_mode('install')
            before = self.module.inventory(self.root)
            self.run_mode('check')
            self.run_mode('install')
            self.run_mode('verify')
        self.assertEqual(self.module.inventory(self.root), before)
        for mode in ('check', 'install', 'verify'):
            self.assertIn(f'{mode}: solver files and module configuration OK', output.getvalue())
        self.assertTrue(self.module.MODULES['cudss'].is_symlink())
        self.assertIn('setenv ORIGINAL retained\n', self.cuda_module.read_text())

    def assert_modes_reject(self, path, permissions, kind, modes=('check', 'install', 'verify')):
        original_mode = path.stat().st_mode & 0o7777
        path.chmod(permissions)
        try:
            for mode in modes:
                with self.subTest(path=path, permissions=oct(permissions), mode=mode):
                    error = io.StringIO()
                    with redirect_stderr(error), patch.object(self.module, 'publish') as publish, \
                            patch.object(self.module, 'configure_module') as configure:
                        with self.assertRaises(SystemExit) as raised:
                            self.run_mode(mode)
                    self.assertEqual(raised.exception.code, 1)
                    self.assertIn(f'Unsafe shared {kind} permissions', error.getvalue())
                    self.assertIn(str(path.resolve()), error.getvalue())
                    self.assertIn(f'mode {permissions:04o}', error.getvalue())
                    publish.assert_not_called()
                    configure.assert_not_called()
                    self.assertEqual(path.stat().st_mode & 0o7777, permissions)
        finally:
            path.chmod(original_mode)

    def test_installed_directory_permissions_in_all_modes(self):
        self.deploy()
        root = self.module.PREFIXES['mumps']
        nested = root / 'lib/deep/empty'
        nested.mkdir(parents=True)
        for path, mode in ((root, 0o700), (root / 'lib', 0o777),
                           (nested.parent, 0o775), (nested, 0o711), (nested, 0o754)):
            self.assert_modes_reject(path, mode, 'directory')

    def test_prepared_directory_permissions_before_install(self):
        root = self.package / 'mumps'
        for path, mode in ((root, 0o700), (root / 'lib', 0o777)):
            self.assert_modes_reject(path, mode, 'directory', modes=('check', 'install'))

    def test_module_target_permissions_in_all_modes(self):
        self.deploy()
        for module in self.module.MODULES.values():
            target = module.resolve()
            original = target.read_bytes()
            for permissions in (0o666, 0o664, 0o600):
                self.assert_modes_reject(target, permissions, 'module file')
                self.assertEqual(target.read_bytes(), original)
        self.assertTrue(self.module.MODULES['cudss'].is_symlink())

    def test_module_update_rechecks_target_permissions(self):
        # Simulate permission changes after the initial check, before the locked update.
        m = self.module
        original = self.cuda_module.read_bytes()
        module_file = m.module_file
        calls = 0

        def changed_target(component):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.cuda_module.chmod(0o666)
            return module_file(component)

        try:
            with patch.object(m, 'module_file', side_effect=changed_target):
                with self.assertRaisesRegex(ValueError, 'Unsafe shared module file permissions'):
                    m.configure_module('cudss')
            self.assertEqual(calls, 2)
            self.assertEqual(self.cuda_module.read_bytes(), original)
            self.assertTrue(m.MODULES['cudss'].is_symlink())
            self.assertFalse(list(self.cuda_module.parent.glob('*.before-sparse-solvers-*')))
            self.assertFalse(list(self.cuda_module.parent.glob('.solver-module-*')))
        finally:
            self.cuda_module.chmod(0o644)


if __name__ == '__main__':
    unittest.main()
