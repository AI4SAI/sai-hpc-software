"""Installer integrity, offline project creation and module routing; no Lean build."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1] / 'deployment/lean-4.36.0'


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, PACKAGE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


inventory = load('lean_inventory', 'inventory.py')
with patch.dict(sys.modules, {'inventory': inventory}):
    installer = load('lean_installer', 'install.py')


class LeanDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.package = self.root / 'package'
        self.package.mkdir()
        self.physical = self.root / 'private'
        self.physical.mkdir()
        self.source = self.root / 'image-root'
        self.prefix = self.source / installer.PREFIX.relative_to('/')
        for relative, text in [('bin/lean', '#!/bin/sh\nexit 99\n'),
                               ('bin/lake', '#!/bin/sh\nexit 99\n'),
                               ('share/mathlib/Mathlib.lean', 'fixture only\n')]:
            path = self.prefix / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(0o755 if relative.startswith('bin/') else 0o644)
        for path in [self.source, *self.source.rglob('*')]:
            if path.is_dir():
                path.chmod(0o755)
        self.rows = inventory.inventory(self.prefix)
        self.image = self.package / 'lean-4.36.0-mathlib-DSPRHBM.sif'
        self.image.write_bytes(b'synthetic image')
        (self.package / installer.MODULE.name).write_bytes((PACKAGE / installer.MODULE.name).read_bytes())
        self.release = dict(prefix=str(installer.PREFIX), version='4.36.0', partition='DSPRHBM',
                            accepted=True, image_sha256=installer.digest(self.image))
        self.freeze()
        binding = patch.object(installer, 'PACKAGE', self.package)
        binding.start()
        self.addCleanup(binding.stop)

    def freeze(self):
        (self.package / 'payload.json').write_text(json.dumps(self.rows))
        (self.package / 'completed.json').write_text(json.dumps(dict(accepted=True,
            prefix=str(installer.PREFIX), image_sha256=self.release['image_sha256'])))
        self.release['files'] = {name: installer.digest(self.package / name) for name in
                                ('payload.json', installer.MODULE.name, 'completed.json')}
        (self.package / 'release.json').write_text(json.dumps(self.release))

    def test_check_is_read_only_and_rejects_changed_image_or_metadata(self):
        release, rows = installer.load()
        installer.check(release, rows, self.physical)
        self.assertEqual(list(self.physical.iterdir()), [])
        self.image.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'SIF checksum changed'):
            installer.check(release, rows, self.physical)
        (self.package / 'payload.json').write_text('[]')
        with self.assertRaisesRegex(ValueError, 'metadata changed'):
            installer.load()

    def test_unaccepted_or_unsafe_inventory_is_refused(self):
        for path in ('../outside', '/absolute'):
            self.rows.append(dict(path=path, kind='file'))
            self.freeze()
            with self.assertRaisesRegex(ValueError, 'unsafe inventory'):
                installer.load()
            self.rows.pop()
        self.release['accepted'] = False
        self.freeze()
        with self.assertRaisesRegex(ValueError, 'wrong release'):
            installer.load()

    @unittest.skipUnless(shutil.which('mksquashfs') and shutil.which('unsquashfs'), 'requires Squashfs tools')
    def test_real_extraction_idempotency_permissions_and_conflict_refusal(self):
        self.image.unlink()
        subprocess.run(['mksquashfs', str(self.source), str(self.image), '-noappend',
                        '-no-progress', '-processors', '1', '-no-xattrs', '-all-root'],
                       check=True, stdout=subprocess.DEVNULL)
        self.release['image_sha256'] = installer.digest(self.image)
        self.freeze()
        release, rows = installer.load()
        # Real Squashfs payload at offset zero; only the SIF table is synthetic.
        with patch.object(installer.subprocess, 'check_output',
                return_value='1|x|x|0-999|FS (Squashfs/*System/amd64)') as table:
            installer.install(release, rows, self.physical)
            installer.install(release, rows, self.physical)
            self.assertEqual(table.call_count, 1)
        target = self.physical / installer.PREFIX.relative_to('/')
        module = self.physical / installer.MODULE.relative_to('/')
        installer.check(release, rows, self.physical, installed=True)
        self.assertEqual(module.read_bytes(), (PACKAGE / installer.MODULE.name).read_bytes())
        target.chmod(0o700)
        self.assertEqual(inventory.inventory(target), rows)
        with self.assertRaisesRegex(ValueError, 'shareable'):
            installer.check(release, rows, self.physical, installed=True)
        target.chmod(0o755)
        (target / 'bin/lean').write_text('owner modification')
        with self.assertRaisesRegex(ValueError, 'installed files differ'):
            installer.install(release, rows, self.physical)
        self.assertEqual((target / 'bin/lean').read_text(), 'owner modification')

    def test_destination_symlink_and_module_conflict_prevent_extraction(self):
        (self.physical / 'opt').symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'), \
                patch.object(installer.subprocess, 'run') as extract:
            installer.install(self.release, self.rows, self.physical)
        extract.assert_not_called()
        (self.physical / 'opt').unlink()
        module = self.physical / installer.MODULE.relative_to('/')
        module.parent.mkdir(parents=True)
        module.write_text('existing administrator module')
        with self.assertRaisesRegex(ValueError, 'existing module differs'), \
                patch.object(installer.subprocess, 'run') as extract:
            installer.install(self.release, self.rows, self.physical)
        extract.assert_not_called()
        self.assertEqual(module.read_text(), 'existing administrator module')

    def test_offline_projects_keep_shared_manifest_unchanged_and_use_path_dependencies(self):
        helper = self.prefix / 'bin/lean-mathlib-new'
        shutil.copyfile(PACKAGE / 'new-project.py', helper)
        manifest = self.prefix / 'share/mathlib/lake-manifest.json'
        manifest.write_text(json.dumps(dict(packages=[dict(name='batteries', scope='leanprover-community',
            configFile='lakefile.toml', manifestFile='lake-manifest.json', type='git',
            url='https://example.invalid/never-fetch', rev='pinned')])))
        before = manifest.read_bytes()
        project = self.root / 'user-proof'
        subprocess.run([sys.executable, str(helper), str(project)], check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(manifest.read_bytes(), before)
        generated = json.loads((project / 'lake-manifest.json').read_text())
        self.assertTrue(generated['fixedToolchain'])
        self.assertTrue(all(p['type'] == 'path' and 'url' not in p and
            Path(p['dir']).is_relative_to(self.prefix / 'share/mathlib') for p in generated['packages']))
        (project / 'Proofs.lean').write_text('user proof')
        repeated = subprocess.run([sys.executable, str(helper), str(project)], capture_output=True)
        self.assertNotEqual(repeated.returncode, 0)
        self.assertEqual((project / 'Proofs.lean').read_text(), 'user proof')

    @unittest.skipUnless(shutil.which('tclsh'), 'requires Tcl')
    def test_module_allocation_guard_help_and_unload(self):
        module = self.root / 'lean.module'
        module.write_text((PACKAGE / installer.MODULE.name).read_text().replace(str(installer.PREFIX), str(self.prefix)))
        harness = r'''
set action [lindex $argv 0]
set env(SLURM_JOB_PARTITION) [lindex $argv 1]
if {[lindex $argv 2] eq "job"} {set env(SLURM_JOB_ID) 123}
proc module-whatis {args} {}
proc module-info {kind value} {global action; return [expr {$value eq $action}]}
proc conflict {args} {}
proc prepend-path {args} {}
proc setenv {key value} {global action env; if {$action eq "remove"} {unset -nocomplain env($key)} else {set env($key) $value}}
if {[catch {source [lindex $argv 3]} message]} {puts stderr $message; exit 1}
if {$action eq "load" && ![info exists env(LEAN_ROOT)]} {exit 2}
if {$action eq "remove" && [info exists env(LEAN_ROOT)]} {exit 3}
'''
        runner = self.root / 'module-check.tcl'
        runner.write_text(harness)
        for action, partition, job, ok in [('load', 'DSPRHBM', 'job', True),
                ('load', '4V100', 'job', False), ('load', 'DSPRHBM', 'none', False),
                ('help', 'none', 'none', True), ('remove', 'none', 'none', True)]:
            with self.subTest(action=action, partition=partition, job=job):
                result = subprocess.run(['tclsh', str(runner), action, partition, job, str(module)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)


if __name__ == '__main__':
    unittest.main()
