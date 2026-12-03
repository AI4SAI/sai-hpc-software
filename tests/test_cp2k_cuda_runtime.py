"""Exercise CP2K's actual launcher shell with real competing shared libraries."""
import json
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('cc'), 'a C compiler is required for real loader tests')
class CP2KRuntimeLoaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workspace = ROOT / '.test-work'
        workspace.mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix='cp2k-loader-', dir=workspace)
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.compat, cls.driver = cls.root / 'saved compat', cls.root / 'host driver'
        for directory in (cls.compat, cls.driver):
            directory.mkdir()
        for directory, name, value in ((cls.compat, 'libcp2k_loader_probe.so', 575),
                                       (cls.driver, 'libcp2k_loader_probe.so', 535),
                                       (cls.driver, 'libcp2k_driver_fallback.so', 123)):
            subprocess.run([shutil.which('cc'), '-shared', '-fPIC', '-x', 'c', '-',
                            '-Wl,-soname,' + name, '-o', str(directory / name)],
                           input=f'int loader_value(void) {{ return {value}; }}\n',
                           text=True, check=True, capture_output=True)
        cls.environment_file = cls.root / 'runtime-env.sh'
        cls.environment_file.write_text('export LD_LIBRARY_PATH=' + shlex.quote(str(cls.compat)) + '\n')
        # Parse the production command, retaining its exact shell code and
        # bash options. Only the container/image and scientific binary are
        # replaced by this local fixture.
        launcher = (ROOT / 'controller/cp2k_runtime.sh').read_text()
        final = launcher[launcher.rindex('"${args[@]}" "$image"'):].replace('\\\n', '')
        words = shlex.split(final)
        start = words.index('/usr/bin/bash')
        code = words.index('-c', start) + 1
        cls.command = words[start:code + 1]
        cls.consumer = (
            'import ctypes,json,os,sys; '
            'library=ctypes.CDLL(sys.argv[1]); '
            'print(json.dumps({"value":library.loader_value(),'
            '"paths":os.environ["LD_LIBRARY_PATH"].split(":")}))'
        )

    def launch(self, library, initial):
        environment = dict(os.environ)
        environment.pop('LD_PRELOAD', None)
        if initial is None:
            environment.pop('LD_LIBRARY_PATH', None)
        else:
            environment['LD_LIBRARY_PATH'] = initial
        result = subprocess.run([*self.command, 'bash', str(self.environment_file),
                                 sys.executable, '-c', self.consumer, library],
                                check=True, text=True, capture_output=True, env=environment)
        return json.loads(result.stdout)

    def test_saved_compat_library_wins_over_same_soname_host_driver(self):
        result = self.launch('libcp2k_loader_probe.so', str(self.driver))
        self.assertEqual(result['value'], 575)
        self.assertEqual(result['paths'], [str(self.compat), str(self.driver)])

    def test_library_absent_from_saved_environment_uses_driver_fallback(self):
        result = self.launch('libcp2k_driver_fallback.so', str(self.driver))
        self.assertEqual(result['value'], 123)
        self.assertEqual(result['paths'], [str(self.compat), str(self.driver)])

    def test_empty_or_unset_initial_path_has_no_current_directory_search(self):
        for initial in ('', None):
            with self.subTest(initial=initial):
                result = self.launch('libcp2k_loader_probe.so', initial)
                self.assertEqual(result['value'], 575)
                self.assertEqual(result['paths'], [str(self.compat)])

    def test_science_trace_records_library_actually_resolved_after_saved_environment(self):
        trace = self.root / 'science-trace'
        trace.mkdir()
        library = self.compat / 'libmpi.so.40'
        subprocess.run([shutil.which('cc'), '-shared', '-fPIC', '-x', 'c', '-',
                        '-Wl,-soname,libmpi.so.40', '-o', str(library)],
                       input='int loader_value(void) { return 575; }\n', text=True, check=True)
        consumer = self.root / 'mpi-consumer'
        subprocess.run([shutil.which('cc'), '-x', 'c', '-', '-L' + str(self.compat),
                        '-l:libmpi.so.40', '-o', str(consumer)],
                       input='int loader_value(void); int main(void) { return loader_value() != 575; }\n',
                       text=True, check=True)
        # Only relocate the container's trace mount to a local test directory.
        command = [word.replace('/sai-cp2k-trace', shlex.quote(str(trace))) for word in self.command]
        env = dict(os.environ, LD_LIBRARY_PATH=str(self.driver),
                   SAI_CP2K_TRACE_RANK='0', SAI_CP2K_TRACE_GPU='false')
        subprocess.run([*command, 'bash', str(self.environment_file), str(consumer)],
                       env=env, text=True, capture_output=True, check=True)
        self.assertIn(str(library), (trace / 'ldd-0.txt').read_text())
        expected = f'libmpi.so.40\t{hashlib.sha256(library.read_bytes()).hexdigest()}\t{library}\n'
        self.assertEqual((trace / 'libraries-0.tsv').read_text(), expected)
        self.assertFalse((trace / 'gpu-0.csv').exists())


if __name__ == '__main__':
    unittest.main()
