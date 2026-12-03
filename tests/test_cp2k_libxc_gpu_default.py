"""Reproduce #6569 with real source/package exports and preserve feature guards."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'controller'))
import cp2k_source_fixes as fixes

FIXTURES = Path(__file__).parent / 'fixtures'
SOURCE_SHA256 = '33d2f8dcf5e86b367a5aa680bd25d2982423d3adba4b89afe04ef20bc8b2b1e3'
PACKAGE_SHA256 = '4018fb2ecc2937987dacdec26c06172e25c627edd2dfffed507b89c89e55ca0c'
CMAKE = os.environ.get('CMAKE_COMMAND') or shutil.which('cmake')


def source_bytes():
    data = gzip.decompress((FIXTURES / 'cp2k_libxc_gpu_3d5d2e53.cmake.gz').read_bytes())
    assert hashlib.sha256(data).hexdigest() == SOURCE_SHA256
    return data


def repaired_source(root):
    original = source_bytes()
    (root / 'CMakeLists.txt').write_bytes(original)
    receipt = fixes.fix_libxc_gpu_default(root, root / 'metadata')
    return (root / 'CMakeLists.txt').read_bytes(), receipt


class LibxcGPUDefaultRepairTests(unittest.TestCase):
    def test_real_source_only_changes_boolean_default_and_records_hashes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            changed, receipt = repaired_source(root)
            expected = source_bytes().replace(
                b'      "${Libxc_ENABLE_CUDA} OR ${Libxc_ENABLE_HIP}"\n', b'      ON\n')
            self.assertEqual(changed, expected)
            self.assertTrue(receipt['applied'])
            self.assertEqual(receipt['before_sha256'], SOURCE_SHA256)
            self.assertEqual(receipt['after_sha256'], hashlib.sha256(changed).hexdigest())
            self.assertEqual(json.loads((root / 'metadata/libxc-gpu-default-fix.json').read_text()), receipt)
            self.assertFalse(fixes.fix_libxc_gpu_default(root, root / 'metadata')['applied'])
            self.assertEqual((root / 'CMakeLists.txt').read_bytes(), changed)

    def test_changed_guard_or_duplicate_declaration_is_rejected_without_edit(self):
        original = source_bytes()
        for changed in (original.replace(b'if(Libxc_ENABLE_CUDA OR Libxc_ENABLE_HIP)', b'if(TRUE)'),
                        original + fixes.LIBXC_GPU_BLOCK.encode()):
            with self.subTest(), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                path = root / 'CMakeLists.txt'
                path.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, 'package capability guards'):
                    fixes.fix_libxc_gpu_default(root, root / 'metadata')
                self.assertEqual(path.read_bytes(), changed)
                self.assertFalse((root / 'metadata').exists())

    def test_unaffected_legacy_default_is_preserved(self):
        legacy = ('cmake_dependent_option(CP2K_ENABLE_LIBXC_GPU "Enable the GPU backend of libxc."\n'
                  '                       ON "CP2K_USE_ACCEL MATCHES \\"CUDA\\"" OFF)\n')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'CMakeLists.txt').write_text(legacy)
            self.assertFalse(fixes.fix_libxc_gpu_default(root, root / 'metadata')['applied'])
            self.assertEqual((root / 'CMakeLists.txt').read_text(), legacy)


@unittest.skipUnless(CMAKE, 'CMake is required for the actual option-semantics regression')
class LibxcGPUConfigurationTests(unittest.TestCase):
    def configure(self, source, *, accelerator='CUDA', explicit=None, cpu_library=False):
        # These are the actual package exports from the accepted Libxc7.1.2
        # cache. Import a placeholder target so its runtime library paths are
        # not needed by this configure-only project; no compiler/GPU executes.
        package = (FIXTURES / 'libxc_7_1_2_cuda_config.cmake').read_bytes()
        self.assertEqual(hashlib.sha256(package).hexdigest(), PACKAGE_SHA256)
        text = source.decode()
        begin = text.index('  if(Libxc_ENABLE_CUDA OR Libxc_ENABLE_HIP)')
        end = text.index('\nif(CP2K_USE_GAUXC)', begin)
        block = text[begin:end].rstrip().removesuffix('endif()')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'LibxcConfig.cmake').write_bytes(package)
            project = ('cmake_minimum_required(VERSION 3.25)\n'
                       'project(libxc_option_regression NONE)\n'
                       'include(CMakeDependentOption)\n'
                       'add_library(Libxc::xc INTERFACE IMPORTED)\n'
                       'include("${CMAKE_CURRENT_SOURCE_DIR}/LibxcConfig.cmake")\n'
                       'file(WRITE "${CMAKE_BINARY_DIR}/exports.txt" '
                       '"${Libxc_ENABLE_CUDA}|${Libxc_ENABLE_HIP}")\n')
            if cpu_library:
                project += 'set(Libxc_ENABLE_CUDA OFF)\nset(Libxc_ENABLE_HIP OFF)\n'
            project += block
            project += ('\nfile(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/feature.txt" '
                        'CONTENT "$<IF:$<BOOL:${CP2K_ENABLE_LIBXC_GPU}>,libxc_gpu,no_offload_libxc>")\n')
            (root / 'CMakeLists.txt').write_text(project)
            args = [CMAKE, '-S', str(root), '-B', str(root / 'build'),
                    '-DCP2K_USE_ACCEL=' + accelerator]
            if explicit is not None:
                args.append('-DCP2K_ENABLE_LIBXC_GPU:BOOL=' + explicit)
            result = subprocess.run(args, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((root / 'build/exports.txt').read_text(), 'ON|')
            return (root / 'build/feature.txt').read_text()

    def test_actual_cuda_package_unset_default_regression(self):
        self.assertEqual(self.configure(source_bytes()), 'no_offload_libxc')
        with tempfile.TemporaryDirectory() as folder:
            changed, _ = repaired_source(Path(folder))
        self.assertEqual(self.configure(changed), 'libxc_gpu')

    def test_explicit_choices_and_cpu_guards_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            changed, _ = repaired_source(Path(folder))
        cases = (
            ({'explicit': 'ON'}, 'libxc_gpu'),
            ({'explicit': 'OFF'}, 'no_offload_libxc'),
            ({'accelerator': 'NONE'}, 'no_offload_libxc'),
            ({'accelerator': 'NONE', 'explicit': 'ON'}, 'no_offload_libxc'),
            ({'cpu_library': True}, 'no_offload_libxc'),
        )
        for options, expected in cases:
            with self.subTest(options=options):
                self.assertEqual(self.configure(source_bytes(), **options), expected)
                self.assertEqual(self.configure(changed, **options), expected)


if __name__ == '__main__':
    unittest.main()
