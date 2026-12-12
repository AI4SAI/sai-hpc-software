"""Offline CMake and ELF exercises for the optional ABACUS LTS entry."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CONTROL = Path(__file__).resolve().parents[1] / 'controller'
CLI = [sys.executable, '-B', CONTROL / 'abacus_lts.py']


@unittest.skipUnless(all(shutil.which(tool) for tool in ('cc', 'c++', 'cmake', 'ldd', 'readelf')),
                     'requires a Linux CMake toolchain')
class LtsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.prefix = self.root / 'candidate'
        self.site = self.root / 'site'
        self.cal = self.root / 'math'
        self.deps = self.root / 'inputs'
        lock = json.loads((CONTROL / 'abacus_dependency_lock.json').read_text())
        roots = {item['name']: self.deps / item['root'] for item in lock['archives']}
        for name in ('LibTorch', 'LibRI', 'LibComm', 'RapidJSON', 'cereal', 'libnpy'):
            root = roots[name]
            (root / 'include').mkdir(parents=True)
            (root / 'LICENSE').write_text(name)
        self.torch = roots['LibTorch']
        for name in ('build-hash', 'build-version'):
            (self.torch / name).write_text('fixture')
        config = self.torch / 'share/cmake/Torch/TorchConfig.cmake'
        config.parent.mkdir(parents=True)
        config.write_text('set(TORCH_CXX_FLAGS "-D_GLIBCXX_USE_CXX11_ABI=1")\n')
        rapid = roots['RapidJSON']
        (rapid / 'include/rapidjson').mkdir()
        (rapid / 'include/rapidjson/document.h').write_text('#define TEST_JSON 1\n')
        (rapid / 'CMakeLists.txt').write_text('''
cmake_minimum_required(VERSION 3.16)
project(Headers NONE)
file(WRITE "${CMAKE_BINARY_DIR}/CMakeFiles/RapidJSONConfig.cmake" "set(RapidJSON_FOUND TRUE)")
install(DIRECTORY include DESTINATION .)
install(DIRECTORY DESTINATION lib/cmake/RapidJSON)
''')
        (self.source / 'CMakeLists.txt').write_text('''
cmake_minimum_required(VERSION 3.16)
project(ABACUS CXX)
option(ENABLE_RAPIDJSON "JSON" OFF)
foreach(flag ENABLE_MPI USE_OPENMP USE_ELPA ENABLE_LCAO ENABLE_LIBXC ENABLE_LIBRI
             ENABLE_LIBCOMM ENABLE_DEEPKS ENABLE_FLOAT_FFTW ENABLE_FFT_TWO_CENTER
             USE_CUDA ENABLE_CUSOLVERMP)
  option(${flag} "LTS feature" OFF)
endforeach()
find_package(RapidJSON REQUIRED CONFIG)
include_directories(${RapidJSON_INCLUDE_PATH})
add_executable(abacus main.cpp)
target_link_directories(abacus PRIVATE "${ELPA_DIR}/lib" "${Torch_DIR}/../../../lib")
target_link_libraries(abacus PRIVATE mpi elpa xc torch_cpu)
if(ENABLE_CUSOLVERMP)
  target_compile_definitions(abacus PRIVATE TEST_CAL)
  target_link_directories(abacus PRIVATE "${CAL_CUSOLVERMP_PATH}")
  target_link_libraries(abacus PRIVATE cal cusolverMp)
endif()
install(PROGRAMS $<TARGET_FILE:abacus> TYPE BIN)
''')
        (self.source / 'main.cpp').write_text(r'''
#include <cstdio>
#include <rapidjson/document.h>
extern "C" int mpi(), elpa(), xc(), torch_cpu(), cal(), cusolverMp();
int main() {
    int ok = TEST_JSON && mpi() && elpa() && xc() && torch_cpu();
#ifdef TEST_CAL
    ok = ok && cal() && cusolverMp();
#endif
    std::puts("ABACUS version v3.10.1");
    return !ok;
}
''')
        (self.cal / 'include').mkdir(parents=True)
        (self.cal / 'include/cal.h').write_text('// CAL fixture')
        (self.site / 'bin').mkdir(parents=True)
        (self.site / 'bin/nvcc').write_text('not executed')
        for root, names in ((self.site, ('mpi', 'xc', 'elpa')),
                            (self.torch, ('torch_cpu',)), (self.cal, ('cal', 'cusolverMp'))):
            (root / 'lib').mkdir()
            for name in names:
                subprocess.run(['cc', '-shared', '-fPIC', '-o', root / 'lib' / f'lib{name}.so',
                                '-x', 'c', '-'], input=f'int {name}(void) {{return 1;}}', text=True, check=True)
        self.build = ['build', self.source, self.deps, self.prefix, '--elpa', self.site, '--cxx', 'c++']
        self.check = ['verify', self.prefix, '--elpa', self.site]
        self.gpu = ['--cuda', self.site, '--arch', '70', '--cal', self.cal]

    def invoke(self, *args, ok=True):
        result = subprocess.run([*CLI, *args], text=True, capture_output=True,
                                env=dict(os.environ, LD_LIBRARY_PATH=str(self.site / 'lib')))
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stderr

    def test_cpu_runtime_survives_input_removal(self):
        self.invoke(*self.build)
        self.assertFalse((self.prefix / 'dependencies/libtorch/include').exists())
        self.assertEqual((self.prefix / 'bin/abacus').stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.prefix / 'dependencies/libtorch/lib/libtorch_cpu.so').stat().st_mode & 0o777, 0o644)
        self.assertTrue((self.prefix / 'share/licenses/libtorch/LICENSE').is_file())
        shutil.rmtree(self.deps)
        self.invoke(*self.check)
        self.assertIn('already exists', self.invoke(*self.build, ok=False))
        (self.prefix / 'dependencies/libtorch/lib/libtorch_cpu.so').unlink()
        self.invoke(*self.check, ok=False)

    def test_cal_selection_and_wrong_runtime(self):
        self.invoke(*self.build, *self.gpu)
        self.invoke(*self.check, '--cal', self.cal)
        self.invoke(*self.check, ok=False)
        shutil.copyfile(self.cal / 'lib/libcal.so', self.site / 'lib/libcal.so')
        self.assertIn('libcal', self.invoke(*self.check, '--cal', self.cal, ok=False))

    def test_wrong_version_does_not_publish(self):
        program = self.source / 'main.cpp'
        program.write_text(program.read_text().replace('v3.10.1', 'v3.10.10'))
        self.assertIn('expected ABACUS version', self.invoke(*self.build, ok=False))
        self.assertFalse(self.prefix.exists())

    def test_incomplete_math_sdk_stops_before_install(self):
        (self.cal / 'include/cal.h').unlink()
        self.assertIn('cal.h', self.invoke(*self.build, *self.gpu, ok=False))
        self.assertFalse(self.prefix.exists())

    def test_existing_empty_prefix_is_preserved(self):
        self.prefix.mkdir()
        before = self.prefix.stat()
        self.assertIn('already exists', self.invoke(*self.build, ok=False))
        self.assertTrue(os.path.samestat(before, self.prefix.stat()))
        self.assertEqual(list(self.prefix.iterdir()), [])
