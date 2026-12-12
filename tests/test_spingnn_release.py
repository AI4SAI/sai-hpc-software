"""Local release, science and native handoff checks. No scheduler or GPU required."""
import ctypes
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

CONTROL = Path(__file__).resolve().parents[1] / 'controller'
sys.path.insert(0, str(CONTROL))
import spingnn_release as release
import spingnn_science as science
from source_cache import checksum


def sample():
    return [dict(variant=name, energy=energy,
                 native=dict.fromkeys(science.FIELDS, 1e-13),
                 oracle=dict.fromkeys(science.FIELDS, 2e-13),
                 lammps=dict.fromkeys(('energy', 'forces', 'spin_forces'), 1e-11))
            for name, energy in [('baseline', 1.0), ('rotated', 1.1)]]


class QualificationTests(unittest.TestCase):
    def test_legacy_gpu_requires_distinct_upstream_source(self):
        self.assertEqual(release.identity('cpu')['source_ref'], 'v2.0.0')
        self.assertNotEqual(release.identity('sm70')['source_ref'], 'v2.0.0')
        self.assertNotEqual(release.inputs('sm70'), release.inputs('cpu'))
        with self.assertRaises(ValueError):
            release.inputs('all')

    def test_both_spins_finite_fp64_errors_and_nontrivial_response(self):
        science.validate(sample())
        for route, value in (('native', 1e-10), ('oracle', float('nan')),
                             ('lammps', 1.01e-11), ('lammps', -1.0)):
            rows = sample()
            rows[1][route]['forces'] = value
            with self.subTest(route=route, value=value), self.assertRaises(ValueError):
                science.validate(rows)
        with self.assertRaises(ValueError):
            science.validate(sample()[:1])
        rows = sample()
        rows[1]['energy'] = rows[0]['energy']
        with self.assertRaises(ValueError):
            science.validate(rows)

    def test_gpu_trace_requires_actual_kernel_instance(self):
        row = '10,105,1,105,105,105,105,0,sp2_evaluate\n'
        science.verify_trace(row)
        for text in ('sp2_evaluate', row.replace(',1,', ',0,'), row.replace('sp2_evaluate', 'cudaLaunchKernel')):
            with self.assertRaises(ValueError):
                science.verify_trace(text)

    @unittest.skipUnless(importlib.util.find_spec('numpy'), 'NumPy required')
    def test_lammps_spin_units_and_atom_order(self):
        import io
        import numpy as np
        ref = dict(total_energy=np.array([2.0]), forces=np.ones((6, 3)),
                   spin_forces=np.full((6, 3), 4.135667403e-3 / math.pi))
        log = 'Step  PotEng\n     0  2.00000\n'
        dump = '#\n' * 9 + ''.join(f'{i} 1 1 1 2 2 2\n' for i in range(1, 7))
        energy, errors = science.lammps_errors(log, io.StringIO(dump), ref)
        self.assertEqual(energy, 2.0)
        self.assertEqual(max(errors.values()), 0.0)
        for changed in (dump.replace('6 1', '1 1'), dump.replace('2 2 2', '2 nan 2')):
            with self.assertRaises(ValueError):
                science.lammps_errors(log, io.StringIO(changed), ref)
        with self.assertRaises(ValueError):
            science.compare(dict.fromkeys(science.FIELDS, np.array([np.nan])),
                            dict.fromkeys(science.FIELDS, np.array([1.])))


class StagingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.prefix = self.work / 'runtime'

    def test_changed_archive_stops_before_build(self):
        for name in release.inputs('cpu'):
            (self.work / name).write_bytes(b'incomplete')
        with self.assertRaisesRegex(ValueError, 'changed input'):
            release.prepare(self.work, self.work / 'unpacked', 'cpu')
        self.assertFalse((self.work / 'unpacked').exists())

    def stage(self, target='cpu'):
        if not shutil.which('cc') or not shutil.which('ldd'):
            self.skipTest('Linux C toolchain required')
        (self.prefix / 'bin').mkdir(parents=True)
        (self.prefix / 'lib').mkdir()
        (self.prefix / 'share').mkdir()
        library = self.prefix / 'lib/libspingnn2.so.1'
        subprocess.run(['cc', '-shared', '-fPIC', '-Wl,-soname,libspingnn2.so.1', '-x', 'c', '-o', library, '-'],
                       input='int abi(void) {return 1;}', text=True, check=True)
        binary = self.prefix / 'bin/lmp_spingnn2'
        subprocess.run(['cc', '-x', 'c', '-', '-x', 'none', library, '-Wl,-rpath,$ORIGIN/../lib', '-o', binary],
                       input='extern int abi(void); int main(void) {return abi() != 1;}', text=True, check=True)
        link = self.prefix / 'bin/lmp'
        link.symlink_to(binary.name)
        identity = dict(release.identity(target), library=checksum(library), lammps_commit=release.LAMMPS)
        (self.prefix / 'share/spingnn.json').write_text(json.dumps(identity))
        evidence = self.work / 'science.json'
        evidence.write_text(json.dumps(sample()))
        (self.work / 'checked.json').write_text(json.dumps(
            dict(inventory=release.inventory(self.prefix), science=checksum(evidence))))
        return library, binary, link

    def test_pack_preserves_link_and_rejects_changes(self):
        library, binary, link = self.stage()
        output = self.work / 'candidate.tar.gz'
        release.pack(self.prefix, self.work, output)
        with tarfile.open(output) as archive:
            item = archive.getmember('spingnn2-v2.0.0-cpu/bin/lmp')
            self.assertTrue(item.issym())
            self.assertEqual(item.linkname, 'lmp_spingnn2')
            self.assertEqual((item.uname, item.gname), ('', ''))
        with self.assertRaises(FileExistsError):
            release.pack(self.prefix, self.work, output)
        changed = self.work / 'unverified.tar.gz'
        shutil.copyfile(library, self.work / library.name)
        with patch.dict(os.environ, LD_LIBRARY_PATH=str(self.work)):
            with self.assertRaisesRegex(ValueError, 'candidate SpinGNN2 library'):
                release.pack(self.prefix, self.work, changed)
        binary.chmod(0o700)
        with self.assertRaisesRegex(ValueError, 'changed'):
            release.pack(self.prefix, self.work, changed)
        link.unlink()
        link.symlink_to(binary)
        with self.assertRaisesRegex(ValueError, 'relative lmp'):
            release.pack(self.prefix, self.work, changed)
        self.assertFalse(changed.exists())

    def test_archive_rejects_build_paths_in_an_extra_elf(self):
        self.stage()
        for flag in ('--enable-new-dtags', '--disable-new-dtags'):
            with self.subTest(flag=flag):
                helper = self.prefix / 'share/helper'
                subprocess.run(['cc', '-shared', '-fPIC', '-x', 'c', '-',
                                f'-Wl,{flag},-rpath,$ORIGIN:{self.work}/builder/lib', '-o', helper],
                               input='int f(void) {return 42;}', text=True, check=True)
                (self.work / 'checked.json').write_text(json.dumps(
                    dict(inventory=release.inventory(self.prefix), science=checksum(self.work / 'science.json'))))
                output = self.work / (flag + '.tar.gz')
                with self.assertRaisesRegex(ValueError, 'runtime search path'):
                    release.pack(self.prefix, self.work, output)
                self.assertFalse(output.exists())

    @unittest.skipUnless(shutil.which('cc') and (shutil.which('chrpath') or shutil.which('patchelf')),
                         'requires cc and an ELF path editor')
    def test_relocated_library_loads_without_the_private_build_path(self):
        for flag in ('--enable-new-dtags', '--disable-new-dtags'):
            with self.subTest(flag=flag):
                library = self.work / (flag + '.so')
                subprocess.run(['cc', '-shared', '-fPIC', '-x', 'c', '-',
                                f'-Wl,{flag},-rpath,$ORIGIN:{self.work}/lib', '-o', library],
                               input='int abi(void) {return 1;}', text=True, check=True)
                release.relocate(library, '$ORIGIN')
                self.assertEqual(release.loader_paths(library), ['$ORIGIN'])
                self.assertEqual(ctypes.CDLL(str(library)).abi(), 1)

    def test_pack_rejects_another_valid_kernel_report(self):
        self.stage('sm80')
        out = self.work / 'result'
        out.mkdir()
        row = '10,105,1,105,105,105,105,0,sp2_evaluate\n'

        def run_science(command, **kwargs):
            (out / 'science.json').write_text(json.dumps(sample()))
            return subprocess.CompletedProcess(command, 0)

        with patch.object(release.subprocess, 'check_output', return_value=row.encode()), \
             patch.object(release, 'verify_runtime', return_value=release.identity('sm80')), \
             patch.object(release.subprocess, 'run', side_effect=run_science):
            release.check(self.prefix, self.work, out)
        release.pack(self.prefix, out, self.work / 'first.tar.gz')
        (out / 'kernels.csv').write_text(row.replace(',1,', ',2,'))
        with self.assertRaisesRegex(ValueError, 'changed'):
            release.pack(self.prefix, out, self.work / 'second.tar.gz')
        self.assertFalse((self.work / 'second.tar.gz').exists())

    @unittest.skipUnless(os.getenv('SPINGNN_TEST_CACHE'), 'requires local upstream input archives')
    def test_pinned_cpu_build_and_load(self):
        subprocess.run([sys.executable, '-B', CONTROL / 'spingnn_release.py', 'build',
                        os.environ['SPINGNN_TEST_CACHE'], self.prefix], check=True)
        info = release.verify_runtime(self.prefix, require_lammps=False)
        self.assertEqual(info['source_commit'], release.RELEASE)
        self.assertFalse((self.prefix / 'lib/cmake').exists())
        library = ctypes.CDLL(str(self.prefix / 'lib/libspingnn2.so.1'))
        self.assertEqual(library.sp2_abi_version(), 1)
        paths = release.loader_paths(self.prefix / 'lib/libspingnn2.so.1')
        self.assertIn(paths, ([], ['$ORIGIN']))
        archive = self.work / 'cpu-runtime.tar.gz'
        with tarfile.open(archive, 'w:gz') as output:
            output.add(self.prefix, arcname='runtime')
        release.verify_archive(archive)
        with self.assertRaisesRegex(ValueError, 'LAMMPS'):
            release.verify_runtime(self.prefix, require_lammps=True)
