"""The public helper installer must preserve existing tools and exact bytes."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'deployment/fuse2fs-1.47.4-sai1'
spec = importlib.util.spec_from_file_location('fuse2fs_public_install', PACKAGE / 'install.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class CandidateBuildTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.site = self.base / 'apptainer.conf'
        self.site.write_text('mount tmp = yes\nbinary path = /usr/bin\n')
        self.output = self.base / 'candidate.tar.gz'
        self.command = [sys.executable, '-B', PACKAGE / 'build-source.py',
                        '--site-config', self.site, '--offline', self.output]

    def test_offline_cache_errors_do_not_download_or_publish(self):
        cache = self.base / 'cache'
        cache.mkdir()
        for args, error in (([], '--offline requires --cache'),
                            (['--cache', cache], 'Missing offline input'),
                            (['--cache', cache], 'SHA-256 mismatch')):
            with self.subTest(error=error):
                if error == 'SHA-256 mismatch':
                    (cache / 'noble-server-cloudimg-amd64-root.tar.gz').write_bytes(b'incomplete')
                result = subprocess.run(self.command + args, env={'PATH': str(self.base)},
                                        text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertFalse(self.output.exists())

    @unittest.skipUnless(os.getenv('FUSE2FS_TEST_CACHE'), 'requires cached source build inputs')
    def test_offline_candidate_payload(self):
        subprocess.run(self.command + ['--cache', os.environ['FUSE2FS_TEST_CACHE']], check=True,
                       stdout=subprocess.DEVNULL)
        with tarfile.open(self.output) as archive:
            files = {m.name: m.mode for m in archive if not m.isdir()}
            self.assertEqual(files, {'payload/' + name: mode for name, mode in deploy.MODES.items()})
            config = archive.extractfile('payload/etc/apptainer.conf').read().decode()
            self.assertIn('mount tmp = yes', config)
            self.assertEqual(config.count('binary path ='), 1)
            self.assertIn(f'binary path = {deploy.PREFIX}/bin:', config)
            self.assertEqual(archive.extractfile('payload/bin/fuse2fs').read(4), b'\x7fELF')


class PublicInstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.package = self.base / 'package'
        self.source = self.package / 'payload'
        self.prefix = self.base / 'tools/fuse2fs/version'
        self.module = self.base / 'modules/fuse2fs/version'
        self.prefix.parent.parent.mkdir(parents=True)
        self.module.parent.parent.mkdir(parents=True)
        files = {}
        for name, mode in deploy.MODES.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('qualified ' + name + '\n')
            path.chmod(mode)
            files[name] = dict(mode=mode, size=path.stat().st_size, sha256=deploy.digest(path))
        for directory in [self.source, *(p for p in self.source.rglob('*') if p.is_dir())]:
            directory.chmod(0o755)
        (self.package / 'modulefile').write_text('test module\n')
        self.release = dict(files=files, module_sha256=deploy.digest(self.package / 'modulefile'))
        for key, value in [('PACKAGE', self.package), ('PREFIX', self.prefix), ('MODULE', self.module)]:
            mocked = patch.object(deploy, key, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_install_exact_payload_and_idempotent_repeat(self):
        deploy.install_files(self.release)
        deploy.verify_tree(self.prefix, self.release['files'])
        self.assertEqual(self.module.read_bytes(), (self.package / 'modulefile').read_bytes())
        deploy.install_files(self.release)
        self.assertEqual(list(self.prefix.parent.iterdir()), [self.prefix])

    @unittest.skipUnless(shutil.which('modulecmd'), 'requires Environment Modules')
    def test_select_and_unload_optional_helper(self):
        release = json.loads((PACKAGE / 'release.json').read_text())
        site = self.base / 'apptainer.conf'
        site.write_text('binary path = /usr/bin\n')
        module = (PACKAGE / 'modulefile').read_text()
        # Relocate only the qualified paths and hashes to the local fixture.
        module = module.replace(release['prefix'], str(self.prefix)).replace(str(deploy.SITE_CONFIG), str(site))
        module = module.replace(release['site_config_sha256'], deploy.digest(site))
        for name in ('bin/fuse2fs', 'etc/apptainer.conf'):
            module = module.replace(release['files'][name]['sha256'], self.release['files'][name]['sha256'])
        (self.package / 'modulefile').write_text(module)
        self.release['module_sha256'] = deploy.digest(self.package / 'modulefile')
        deploy.install_files(self.release)
        modules = self.module.parent.parent
        (modules / 'apptainer').mkdir()
        (modules / 'apptainer/1.4.4').write_text('#%Module1.0\n')
        script = r'''
            module() { local out; out=$("$1" bash "$2" "$3") && eval "$out"; }
            module "$1" load apptainer/1.4.4
            test "$APPTAINER_CONFIG_FILE" = "$2"
            old_path=$PATH
            module "$1" load fuse2fs/version
            test "$(command -v fuse2fs)" = "$3/bin/fuse2fs"
            test "$FUSE2FS_ROOT" = "$3"
            test "$APPTAINER_CONFIG_FILE" = "$3/etc/apptainer.conf"
            module "$1" unload fuse2fs/version
            test "$APPTAINER_CONFIG_FILE" = "$2"
            test -z "$FUSE2FS_ROOT"
            test "$PATH" = "$old_path"
        '''
        result = subprocess.run(['bash', '-ec', script, 'bash', shutil.which('modulecmd'), site, self.prefix],
                                env={'HOME': str(self.base), 'MODULEPATH': str(modules),
                                     'APPTAINER_CONFIG_FILE': str(site), 'PATH': os.defpath},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_module_conflict_prevents_application_publication(self):
        self.module.parent.mkdir()
        self.module.write_text('existing unrelated module')
        with self.assertRaisesRegex(ValueError, 'Refusing to replace'):
            deploy.install_files(self.release)
        self.assertFalse(self.prefix.exists())
        self.assertEqual(self.module.read_text(), 'existing unrelated module')

    def test_changed_existing_driver_is_never_overwritten(self):
        deploy.install_files(self.release)
        binary = self.prefix / 'bin/fuse2fs'
        binary.chmod(0o755)
        binary.write_text('different build')
        with self.assertRaisesRegex(ValueError, 'differs from release'):
            deploy.install_files(self.release)
        self.assertEqual(binary.read_text(), 'different build')

    def test_source_change_cannot_publish_prefix_or_module(self):
        source = self.source / 'etc/apptainer.conf'
        source.chmod(0o644)
        source.write_text('modified')
        with self.assertRaisesRegex(ValueError, 'Source changed'):
            deploy.install_files(self.release)
        self.assertFalse(self.prefix.exists())
        self.assertFalse(self.module.exists())

    def test_redirected_destination_parent_is_rejected(self):
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        self.prefix.parent.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'Symlink'):
            deploy.install_files(self.release)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_unexpected_payload_files_are_rejected(self):
        (self.source / 'custom-test.py').write_text('unwanted public test')
        with self.assertRaisesRegex(ValueError, 'Unexpected/missing'):
            deploy.verify_tree(self.source, self.release['files'])

    def test_atomic_publication_cannot_replace_even_an_empty_destination(self):
        source, target = self.base / 'source', self.base / 'existing'
        source.mkdir()
        target.mkdir()
        with self.assertRaises(FileExistsError):
            deploy.rename_new(source, target)
        self.assertTrue(source.is_dir())
        self.assertTrue(target.is_dir())


if __name__ == '__main__':
    unittest.main()
