"""Offline fixtures for the opt-in CP2K suite. No CP2K binary or devices required."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'controller'))
import cp2k_regtest as suite
from cp2k_feature_contract import BASE_FLAGS, GPU_FLAGS

BINARY = '/example/bin/cp2k.psmp'
IMAGE = 'c' * 64


def upstream_fixture():
    source = {
        'tests/do_regtest.py': b'from matchers import run_matcher\n',
        'tests/matchers.py': b'from matcher_classes import Matcher\nrun_matcher = Matcher\n',
        'tests/matcher_classes.py': b'Matcher = object\n',
        'tests/SLOW_TESTS_SUPPRESSIONS': b'',
        'tests/HUGE_TESTS_SUPPRESSIONS': b'',
    }
    source['tests/QS/sample_xyz/SI_8.xyz'] = b'1\nSi fixture\nSi 0 0 0\n'
    for directory, inputs in suite.CASES.items():
        specs = []
        for name in inputs:
            solver = ('  PREFERRED_DIAG_LIBRARY CUSOLVER\n' if directory == 'regtest-cusolver'
                      else '' if name == 'tailblock_hang.inp'
                      else '  PREFERRED_DIAG_LIBRARY ELPA\n  ELPA_NEIGVEC_MIN 1\n  ELPA_QR T\n')
            text = ('&GLOBAL\n' + solver + '  RUN_TYPE ENERGY\n&END\n&FORCE_EVAL\n'
                    '  &DFT\n    BASIS_SET_FILE_NAME BASIS_MOLOPT\n    &SCF\n'
                    '      EPS_SCF 1.0E-7\n      MAX_SCF 5\n      IGNORE_CONVERGENCE_FAILURE T\n'
                    '    &END\n  &END\n&END\n')
            source[f'tests/QS/{directory}/{name}'] = text.encode()
            match = '[]' if name == 'tailblock_hang.inp' else '[{matcher="E_total", tol=2e-14, ref=-17.25}]'
            specs.append(json.dumps(name) + ' = ' + match)
        source[f'tests/QS/{directory}/TEST_FILES.toml'] = ('\n'.join(specs) + '\n').encode()
    return source


def write_results(task, revision):
    def write(relative, text):
        path = task / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    flags = BASE_FLAGS | GPU_FLAGS | {'libxs', 'libxsmm', 'libxc_gpu', 'libwignernj', 's_dftd3', 'openblas'}
    write('results/version.txt', ' CP2K version 2026.2\n cp2kflags: ' + ' '.join(sorted(flags)) + '\n')
    write('results/harness-exit-code', '0\n')
    write('results/regtest.log', 'Number of FAILED tests 0\nNumber of WRONG tests 0\n'
          'Number of CORRECT tests 9\nStatus: OK\n')
    devices = [f'GPU-{i}' for i in range(4)]
    write('results/devices.json', json.dumps(devices))
    for directory, inputs in suite.CASES.items():
        for name, timer in inputs.items():
            folder = f'results/regtesting/TEST-fixture/QS/{directory}'
            write(f'{folder}/{name}', (task / f'tests/QS/{directory}/{name}').read_text())
            output = (' CP2K| source code revision number: ' + revision[:12] + '\n'
                      'GLOBAL| Diagonalization library cuSOLVER\n Total energy: -17.25\n'
                      'SCF run NOT converged\nPROGRAM ENDED AT now\n')
            if timer:
                output += f' {timer} 5 1.0 0.1 0.2 0.3 0.4\n'
            write(f'{folder}/{name}.out', output)
            for rank in range(4):
                trace = dict(rank=rank, size=4, omp_threads=4, cores=[[0, rank*4+i] for i in range(4)],
                    gpu=devices[rank], binary=BINARY,
                    image_sha256=IMAGE)
                write(f'{folder}/rank-{name}-{rank}.json', json.dumps(trace))


class RegressionSuiteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = upstream_fixture()

    def test_pinned_git_prepare_and_external_results(self):
        repo = self.root / 'source'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        for name, content in self.source.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        subprocess.run(['git', 'add', 'tests'], cwd=repo, check=True)
        subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.org',
                        'commit', '-qm', 'suite inputs'], cwd=repo, check=True)
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
        (repo / 'tests/matchers.py').unlink()
        task = self.root / 'task'
        cmd = [sys.executable, '-B', suite.__file__]
        args = [str(repo), revision, str(task)]
        prepared = subprocess.check_output(cmd + ['prepare', *args])
        self.assertEqual(json.loads(prepared)['prepared'], 9)
        subprocess.run([sys.executable, '-B', '-E', '-S', str(task / 'tests/do_regtest.py')], check=True)
        write_results(task, revision)
        verify = cmd + ['verify', *args, '--image-sha256', IMAGE, '--binary', BINARY]
        verified = json.loads(subprocess.check_output(verify))
        self.assertEqual(verified['reported_checks'], 9)
        self.assertEqual(verified['numerical_checks'], 8)
        self.assertEqual(sum(c['coverage'] != 'control' for c in verified['cases']), 6)
        self.assertEqual(len(verified['cases']), 9)
        refused = subprocess.run(cmd + ['prepare', *args], capture_output=True)
        self.assertNotEqual(refused.returncode, 0)
        opposite = task / 'results/regtesting/TEST-fixture/QS/regtest-cusolver/Si8-generalized-complex.inp.out'
        opposite.write_text(opposite.read_text().replace('cp_cfm_general_cusolver', 'cp_fm_diag_cusolver'))
        denied = subprocess.run(verify, text=True, capture_output=True)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('dispatch differs', denied.stderr)

    def test_matcher_data_and_transitive_imports_are_required(self):
        self.source['tests/do_regtest.py'] = (
            b'from pathlib import Path\nimport helper\nPath(__file__).with_name("matchers.toml").read_text()\n')
        self.source['tests/matchers.toml'] = b'[E_total]\ncolumn = 3\n'
        self.source['tests/helper.py'] = b'from matcher_classes import Matcher\n'
        packaged = suite.prepare(self.source.__getitem__)
        for name in ('matcher_classes.py', 'matchers.toml', 'QS/sample_xyz/SI_8.xyz'):
            with self.subTest(name=name):
                key = 'tests/' + name
                self.assertEqual(packaged[key], self.source[key])
                incomplete = self.source.copy()
                del incomplete[key]
                with self.assertRaises(KeyError):
                    suite.prepare(incomplete.__getitem__)

    def test_only_adapted_standard_solves_receive_the_upstream_threshold(self):
        native = 'tests/QS/regtest-cusolver/Si8-generalized.inp'
        self.source[native] = self.source[native].replace(b'&GLOBAL\n', b'&GLOBAL\n  CUSOLVER_N_MIN 64\n')
        result = suite.prepare(self.source.__getitem__)
        for directory, inputs in suite.CASES.items():
            spec = f'tests/QS/{directory}/TEST_FILES.toml'
            self.assertEqual(suite.specs(result[spec].decode()), suite.specs(self.source[spec].decode()))
            for name, timer in inputs.items():
                path = f'tests/QS/{directory}/{name}'
                data = result[path]
                if directory == 'regtest-cusolver':
                    self.assertEqual(data, self.source[path])
                else:
                    self.assertIn(b'PREFERRED_DIAG_LIBRARY CUSOLVER', data)
                    self.assertEqual(b'CUSOLVER_N_MIN 64' in data, timer == 'cp_fm_diag_cusolver')
                    self.assertEqual(b'DIRECT_GENERALIZED_DIAGONALIZATION F' in data,
                                     timer == 'cp_fm_diag_cusolver')
                    self.assertEqual(data.split(b'&FORCE_EVAL')[1], self.source[path].split(b'&FORCE_EVAL')[1])

    def test_verify_rejects_incomplete_or_inconsistent_results(self):
        files = suite.prepare(self.source.__getitem__)
        for name, data in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        revision = 'a' * 40
        write_results(self.root, revision)
        folder = 'results/regtesting/TEST-fixture/QS/regtest-cusolver/'
        out = folder + 'Si8-generalized.inp.out'
        trace = folder + 'rank-Si8-generalized.inp-1.json'
        for relative, old, new in [
            ('results/harness-exit-code', '0', '1'),
            ('results/regtest.log', 'CORRECT tests 9', 'CORRECT tests 8'),
            ('results/version.txt', 'libxc_gpu', ''),
            ('tests/matchers.py', 'run_matcher', 'changed'),
            (folder + 'Si8-generalized.inp', 'ENERGY', 'MD'),
            (out, 'cp_fm_general_cusolver', 'cp_fm_diag_cusolver'),
            (out, 'cp_fm_general_cusolver 5', 'cp_fm_general_cusolver 0'),
            (out, revision[:12], 'd' * 12),
            (out, '-17.25', '-16.25'),
            (out, '-17.25', 'NaN'),
            (trace, IMAGE, 'e' * 64),
            (trace, 'GPU-1', 'GPU-0'),
            (trace, '[0, 4]', '[0, 0]'),
        ]:
            with self.subTest(relative=relative, old=old):
                path = self.root / relative
                before = path.read_text()
                self.assertIn(old, before)
                path.write_text(before.replace(old, new))
                try:
                    with self.assertRaises(ValueError):
                        suite.verify(self.root, files, revision, BINARY, IMAGE)
                finally:
                    path.write_text(before)

    def test_selection_and_fortran_exponents(self):
        for matcher, text in (
            ('M095', 'Fermi energy: 2.5D-1'),
            ('M011', 'ENERGY| Total FORCE_EVAL ( QS ) energy [hartree] 0.25'),
        ):
            check = dict(matcher=matcher, tol=1e-10, ref=0.25)
            self.assertEqual(suite.numeric_result(text, check)['value'], 0.25)
            with self.assertRaises(ValueError):
                suite.numeric_result('no measurement', check)
