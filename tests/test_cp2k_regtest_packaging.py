"""Exercise real frozen upstream harnesses without CP2K, MPI or Slurm."""
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'controller'))
import cp2k_regtest_suite as suite


def snapshot(revision):
    path = Path(__file__).parent / 'fixtures' / ('cp2k-regtest-' + revision + '.tar.gz')
    with tarfile.open(path) as archive:
        return {member.name: archive.extractfile(member).read()
                for member in archive.getmembers() if member.isfile()}


class PackagingTests(unittest.TestCase):
    def test_real_old_and_toml_harnesses_start_with_standard_library_only(self):
        for revision, matcher in [('6b9d895f2f6e', 'matchers.py'),
                                  ('3d5d2e53f790', 'matchers.toml')]:
            with self.subTest(revision=revision), tempfile.TemporaryDirectory() as temporary:
                source = snapshot(revision)
                task = Path(temporary)
                files = suite.prepare(source.__getitem__, task)
                self.assertIn('tests/' + matcher, files)
                self.assertIn('tests/matcher_classes.py', files)
                result = subprocess.run([sys.executable, '-E', '-S',
                    str(task / 'tests/do_regtest.py'), '--help'],
                    cwd=task, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('--mpiranks', result.stdout)
                self.assertEqual(files, suite.prepare(source.__getitem__))
                count = 0
                for directory, inputs in suite.CASES.items():
                    relative = f'tests/QS/{directory}/TEST_FILES.toml'
                    original = suite.specs(source[relative].decode())
                    self.assertEqual(suite.specs((task / relative).read_text()),
                                     {name: original[name] for name in inputs})
                    count += len(inputs)
                self.assertEqual(count, 9)

    def test_missing_import_table_or_coordinate_fails_before_submission(self):
        for missing in ('matcher_classes.py', 'matchers.toml', 'QS/sample_xyz/SI_8.xyz'):
            with self.subTest(missing=missing):
                source = snapshot('3d5d2e53f790')
                del source['tests/' + missing]
                with self.assertRaisesRegex(KeyError, missing):
                    suite.prepare(source.__getitem__)

    def test_transitive_helper_is_packaged_and_missing_helper_is_not_ignored(self):
        source = snapshot('3d5d2e53f790')
        source['tests/do_regtest.py'] += b'\nimport regtesting\n'
        source['tests/regtesting.py'] = b'from helper import validate\n'
        source['tests/helper.py'] = b'def validate(): pass\n'
        files = suite.prepare(source.__getitem__)
        self.assertIn('tests/regtesting.py', files)
        self.assertIn('tests/helper.py', files)
        del source['tests/helper.py']
        with self.assertRaisesRegex(KeyError, 'helper.py'):
            suite.prepare(source.__getitem__)

    def test_removed_toml_reproduces_real_startup_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            task = Path(temporary)
            suite.prepare(snapshot('3d5d2e53f790').__getitem__, task)
            (task / 'tests/matchers.toml').unlink()
            result = subprocess.run([sys.executable, '-E', '-S',
                str(task / 'tests/do_regtest.py'), '--help'],
                cwd=task, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('matchers.toml', result.stderr)
            self.assertIn('FileNotFoundError', result.stderr)


if __name__ == '__main__':
    unittest.main()
