"""Presence is mandatory; it does not substitute for scientific benchmarks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
import abacus_dependencies as deps
import abacus_features as features
import software_controller as controller
from source_cache import checksum


class ParityTests(unittest.TestCase):
    def test_pinned_gaas_cases_match_last_upstream_files(self):
        # Git blobs at 57df2570, immediately before the GPU suite was removed.
        inputs = {"cg": "ddcae1a01b8e5a887ef611fae20a9500ee7c69a2",
                  "bpcg": "53cfde6f4361e6cca9ec40bf180d86471f72cf9f"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            deps.stage_pw_cases(root)
            for solver, blob in inputs.items():
                for name, expected in (("INPUT", blob),
                                       ("KPT", "28006d5e2dfdac078ee22699361195c48ab75f83"),
                                       ("STRU", "b03baadd25e1ee12756ad2f470fed693348e97d4")):
                    content = (root / solver / name).read_bytes()
                    git_blob = f"blob {len(content)}\0".encode() + content
                    self.assertEqual(hashlib.sha1(git_blob).hexdigest(), expected)

    def test_damaged_gaas_case_stops_before_staging(self):
        lock = deps.load_lock()
        lock["plane_wave_cases"]["files"]["bpcg"]["text"] += "bndpar 1\n"
        with tempfile.TemporaryDirectory() as directory, patch.object(deps, "load_lock", return_value=lock):
            with self.assertRaisesRegex(ValueError, "changed ABACUS plane-wave fixture: bpcg"):
                deps.stage_pw_cases(Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])

    def setUp(self):
        self.lock = deps.load_lock()
        self.prefix = Path("/opt/software/abacus/v1/4v100-avx512")
        self.info = "\n".join(f"{key}: yes" for key in
                              self.lock["required_info"] + self.lock["required_gpu_info"])
        self.info = self.info.replace("LibRI Support: yes", "LibRI Support: yes (v2.1.1)")
        self.info = self.info.replace("LibTorch Support: yes", "LibTorch Support: yes (v2.1.2)")
        self.cache = "\n".join(f"{key}:BOOL=ON" for key in
                               self.lock["required_options"] + self.lock["required_gpu_options"])
        self.info += '\nRapidJSON Support: yes (v1.1.0)'
        self.cache += '\nENABLE_RAPIDJSON:BOOL=ON'
        self.cache += '\nENABLE_LIBXC_CUDA:BOOL=ON\nLibxc_DIR:PATH=' + features.libxc_root("4v100-avx512") + '/lib/cmake/Libxc'
        self.ldd = "\n".join([
            "libxc.so.15 => " + features.libxc_root("4v100-avx512") + "/lib/libxc.so.15",
            "libelpa_openmp.so.19 => /opt/devtools/elpa/elpa-2026.02.001-2603-gnu-avx512/nvidia/lib/libelpa_openmp.so.19",
            f"libtorch_cpu.so => {self.prefix}/dependencies/libtorch/lib/libtorch_cpu.so",
            f"libnep.so => {self.prefix}/dependencies/nep/lib/libnep.so",
            "libcusolverMp.so.0 => /opt/devtools/nvidia/mp_libs/lib/libcusolverMp.so.0",
            "libcublasmp.so.0 => /opt/devtools/nvidia/mp_libs/lib/libcublasmp.so.0",
            "libnccl.so.2 => /opt/devtools/nvidia/nccl_2.29.3/lib/libnccl.so.2",
        ])

    def check(self, *, info=None, cache=None, ldd=None, target="4v100-avx512"):
        return features.check_features(self.info if info is None else info,
                                       self.cache if cache is None else cache,
                                       self.ldd if ldd is None else ldd,
                                       target, self.prefix, self.lock)

    def test_union_baseline_requires_all_preinstalled_optional_features(self):
        result = self.check()
        self.assertIn("compile/link presence", result["scope"])
        for label in self.lock["required_info"]:
            with self.subTest(label=label):
                with self.assertRaisesRegex(ValueError, "feature parity failed"):
                    self.check(info=self.info.replace(f"{label}: yes", f"{label}: no"))

    def test_nep_151_requires_packaged_library_for_both_cmake_interfaces(self):
        packaged = self.ldd.replace("libnep.so", "libnep_cpu.so")
        for setting in ("NEP_CPU_DIR:PATH=/prefix/nep/lib/cmake/NEP_CPU",
                        "NEP_LIBRARY:FILEPATH=/prefix/nep/lib/libnep_cpu.so"):
            with self.subTest(setting=setting):
                cache = self.cache + "\n" + setting
                self.check(cache=cache, ldd=packaged)
                with self.assertRaisesRegex(ValueError, "libnep_cpu.so must resolve"):
                    self.check(cache=cache, ldd=self.ldd)

    def test_full_profile_requires_every_added_backend_and_site_mpi(self):
        profile = json.loads((ROOT / 'controller/abacus_full_profile.json').read_text())
        self.assertFalse(profile['enabled'])
        self.lock['full_features'] = profile
        self.lock['required_options'] += profile['required_options']
        self.lock['required_info'] += profile['required_info']
        self.cache += '\n' + '\n'.join(key + ':BOOL=ON' for key in profile['required_options'])
        self.info += '\n' + '\n'.join(key + ': yes' for key in profile['required_info'])
        self.ldd = self.ldd.replace(str(self.prefix / 'dependencies/libtorch/lib'), profile['ml_root'] + '/lib')
        self.ldd += '\n' + '\n'.join(name + ' => ' + profile['ml_root'] + '/lib/' + name for name in
                                     ('libdeepmd_c.so', 'libtensorflow_cc.so.2'))
        self.ldd += '\nlibmpi.so.40 => /opt/devtools/openmpi/openmpi-5.0.10-nvhpc263-gnu-cuda12-avx512/lib/libmpi.so.40'
        self.check()
        for label in profile['required_info']:
            with self.assertRaises(ValueError):
                self.check(info=self.info.replace(label + ': yes', label + ': no'))
        with self.assertRaises(ValueError):
            self.check(ldd=self.ldd.replace('/opt/devtools/openmpi/openmpi-5.0.10-nvhpc263-gnu-cuda12-avx512/lib', profile['ml_root'] + '/lib'))

    def test_external_ml_elf_roots_remain_explicit(self):
        root = '/opt/apps/conda_env/deepmd-kit-3.1.2'
        binary = self.prefix / 'bin/abacus'
        dynamic = '(RUNPATH) Library runpath: [' + root + '/lib]'
        with self.assertRaises(ValueError):
            features.check_dynamic(dynamic, binary, self.prefix)
        features.check_dynamic(dynamic, binary, self.prefix, [root])
        with self.assertRaises(ValueError):
            features.check_dynamic(dynamic.replace('3.1.2', 'unreviewed'), binary, self.prefix, [root])

    def test_json_backend_follows_actual_declared_source_option(self):
        self.assertEqual(deps.json_backend('option(ENABLE_RAPIDJSON "JSON" OFF)'), 'rapidjson')
        modern = ('option(ENABLE_JSON "JSON" OFF)\n'
                  'if(DEFINED CACHE{ENABLE_RAPIDJSON})\nmessage(FATAL_ERROR "removed")\nendif()')
        self.assertEqual(deps.json_backend(modern), 'nlohmann')
        for source in ('', modern + '\noption(ENABLE_RAPIDJSON "old" OFF)',
                       '# option(ENABLE_JSON "comment only" OFF)'):
            with self.assertRaises(ValueError):
                deps.json_backend(source)

    def test_hse_fixture_accepts_reviewed_release_and_develop_layouts(self):
        for relative in ("08_EXX/01_GO_S1_HSE", "08_RI/scf_hse_gamma"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary)
                case = source / "tests" / relative
                case.mkdir(parents=True)
                (case / "INPUT").write_text(
                    "INPUT_PARAMETERS\nsuffix autotest\ncalculation scf\ndft_functional hse\n"
                    "basis_type lcao\ngamma_only 1\nnspin 1\n")
                names = ("H_ONCV_PBE-1.0.upf", "O_ONCV_PBE-1.0.upf",
                         "H_gga_6au_60Ry_1s.orb", "O_gga_6au_60Ry_1s1p.orb")
                (case / "STRU").write_text("\n".join(names) + "\n")
                (case / "KPT").write_text("Gamma\n1 1 1 0 0 0\n")
                (case / "result.ref").write_text("etotref -428.99\n")
                pp = source / "tests/PP_ORB"
                pp.mkdir()
                for name in names:
                    (pp / name).write_text("pinned-source-data\n")
                self.assertEqual(deps.hse_case_source(source), case)
                original = (case / "INPUT").read_text()
                for changed in (original.replace("calculation scf", "calculation md"),
                                original.replace("dft_functional hse", "dft_functional pbe"),
                                original + "nspin 2\n"):
                    (case / "INPUT").write_text(changed)
                    with self.assertRaises(ValueError):
                        deps.hse_case_source(source)
                (case / "INPUT").write_text(original)
                (pp / names[0]).unlink()
                with self.assertRaisesRegex(ValueError, "must be complete"):
                    deps.hse_case_source(source)

    def test_hse_fixture_rejects_missing_or_ambiguous_source_layout(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            with self.assertRaisesRegex(ValueError, "exactly one reviewed"):
                deps.hse_case_source(source)
            for relative in ("08_EXX/01_GO_S1_HSE", "08_RI/scf_hse_gamma"):
                (source / "tests" / relative).mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "exactly one reviewed"):
                deps.hse_case_source(source)

    def test_dftd4_export_repair_restores_cmake_variable_guards(self):
        templates = {
            'config/template.cmake': ('OpenMP',),
            'subprojects/mctc-lib/config/template.cmake': ('OpenMP', 'JSON', 'JSON'),
            'subprojects/multicharge/config/template.cmake': ('OpenMP',),
        }
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            originals = {}
            for relative, flags in templates.items():
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                contents = 'set("@PROJECT_NAME@_WITH_OpenMP" @WITH_OpenMP@)\n'
                contents += ''.join(f'if(NOT TARGET "dependency" AND "@PROJECT_NAME@_WITH_{flag}")\n'
                                    '  find_dependency("dependency")\nendif()\n' for flag in flags)
                path.write_text(contents)
                originals[path] = contents
            finder = source / 'subprojects/multicharge/config/cmake/Findcustom-lapack.cmake'
            finder.parent.mkdir(parents=True, exist_ok=True)
            finder.write_text('find_package("LAPACK" REQUIRED)\n')
            # A changed upstream template must not partially modify other files.
            last = source / 'subprojects/multicharge/config/template.cmake'
            last.write_text('unexpected source')
            with self.assertRaisesRegex(ValueError, 'unexpected DFT-D4'):
                deps.repair_dftd4_cmake(source)
            for path, contents in originals.items():
                if path != last:
                    self.assertEqual(path.read_text(), contents)
            last.write_text(originals[last])
            deps.repair_dftd4_cmake(source)
            self.assertIn('if(TARGET "LAPACK::LAPACK")\n  set(custom-lapack_FOUND TRUE)', finder.read_text())
            for path, contents in originals.items():
                self.assertEqual(path.read_text(),
                                 contents.replace('AND "@PROJECT_NAME@_WITH_OpenMP")',
                                                  'AND @PROJECT_NAME@_WITH_OpenMP)')
                                         .replace('AND "@PROJECT_NAME@_WITH_JSON")',
                                                  'AND @PROJECT_NAME@_WITH_JSON)'))
            # Not a generic blind text rewrite; reapplying must fail closed.
            with self.assertRaisesRegex(ValueError, 'unexpected DFT-D4'):
                deps.repair_dftd4_cmake(source)

    def test_full_recipe_prepares_local_dftd4_packages_before_configure(self):
        recipe = (ROOT / 'controller/abacus_full_dependencies.sh').read_text()
        self.assertLess(recipe.index('repair-dftd4-cmake'), recipe.index('full_build_install test-drive'))
        self.assertLess(recipe.index('full_build_install test-drive'), recipe.index('for package in toml-f'))
        self.assertIn('test -s "$full_deps/lib/cmake/test-drive/test-drive-config.cmake"', recipe)
        self.assertIn('-DENABLE_TESTING=OFF', recipe)
        for package in ('MCTCLIB', 'MSTORE', 'MULTICHARGE', 'TEST_DRIVE'):
            self.assertIn(f'-D{package}_FIND_METHOD=cmake', recipe)
        self.assertNotIn('-DWITH_OpenMP=OFF', recipe)

    def test_json_presence_gate_accepts_new_backend_without_weakening_requirement(self):
        cache = self.cache.replace('ENABLE_RAPIDJSON', 'ENABLE_JSON')
        info = self.info.replace('RapidJSON Support: yes (v1.1.0)',
                                 'JSON Support: yes (nlohmann-json v3.12.0)')
        result = self.check(cache=cache, info=info)
        self.assertIn('ENABLE_JSON', result['required_options'])
        self.assertNotIn('ENABLE_RAPIDJSON', result['required_options'])
        for bad_cache, bad_info in (
                (cache.replace('ENABLE_JSON:BOOL=ON', 'ENABLE_JSON:BOOL=OFF'), info),
                (cache, info.replace('JSON Support: yes', 'JSON Support: no')),
                (cache + '\nENABLE_RAPIDJSON:BOOL=OFF', info),
                (cache.replace('ENABLE_JSON:BOOL=ON', ''), info),
                (self.cache, self.info.replace('RapidJSON Support: yes', 'RapidJSON Support: no'))):
            with self.assertRaises(ValueError):
                self.check(cache=bad_cache, info=bad_info)

    def test_installed_feature_checker_reuses_shared_hash_without_exporter_dependency(self):
        self.assertIs(features.checksum, checksum)
        # Exercise the copied installation, without repo/controller on sys.path.
        with tempfile.TemporaryDirectory() as temporary:
            installed = Path(temporary)
            files = ("abacus_features.py", "release_contract.py", "resolve_source.py",
                     "remote_controller.py", "source_cache.py")
            for name in files:
                shutil.copy2(ROOT / "controller" / name, installed / name)
            # Isolated mode excludes the checkout; add only installed metadata.
            result = subprocess.run([sys.executable, "-I", "-c",
                "import runpy,sys; sys.path.insert(0,sys.argv[1]); sys.argv=[sys.argv[1]+'/abacus_features.py','--help']; runpy.run_path(sys.argv[0],run_name='__main__')",
                str(installed)], check=True, capture_output=True, text=True)
            self.assertIn("--native-phase", result.stdout)
            self.assertFalse((installed / "export_native.py").exists())
        entry = (ROOT / "controller/container_entry.sh").read_text()
        self.assertIn('/control/source_cache.py "$INSTALL_PREFIX/share/sai/"', entry)

    def test_options_and_minimum_versions_cannot_silently_regress(self):
        for option in self.lock["required_options"] + self.lock["required_gpu_options"]:
            with self.subTest(option=option):
                with self.assertRaises(ValueError):
                    self.check(cache=self.cache.replace(f"{option}:BOOL=ON", f"{option}:BOOL=OFF"))
        for version in ("v2.1.1", "v2.1.2"):
            with self.assertRaises(ValueError):
                self.check(info=self.info.replace(version, "v1.0.0"))

    def test_cpu_retains_full_cpu_features_without_requiring_gpu_support(self):
        cache = "\n".join(f"{key}:BOOL=ON" for key in self.lock["required_options"]) + "\nUSE_CUDA:BOOL=OFF\nENABLE_RAPIDJSON:BOOL=ON"
        cache += '\nLibxc_DIR:PATH=' + features.libxc_root("dsprhbm") + '/lib/cmake/Libxc'
        ldd = self.ldd.replace("gnu-avx512/nvidia", "gnu-avx512/cpu").replace(features.libxc_root("4v100-avx512"), features.libxc_root("dsprhbm"))
        self.check(cache=cache, target="dsprhbm", ldd=ldd)
        with self.assertRaises(ValueError):
            self.check(cache=cache.replace("USE_CUDA:BOOL=OFF", "USE_CUDA:BOOL=ON"), target="dsprhbm", ldd=ldd)

    def test_gpu_elpa_rejects_legacy_and_wrong_partition_libraries(self):
        for target, variant in (("4v100-avx512", "avx512"), ("16v100-avx2", "avx2"),
                                ("8v100v0-avx512", "avx2")):
            with self.subTest(target=target):
                ldd = self.ldd.replace("gnu-avx512/nvidia", "gnu-" + variant + "/nvidia")
                ldd = ldd.replace(features.libxc_root("4v100-avx512"), features.libxc_root(target))
                cache = self.cache.replace(features.libxc_root("4v100-avx512"), features.libxc_root(target))
                self.check(target=target, ldd=ldd, cache=cache)
                for wrong in ("gnu/nvidia", "gnu-avx512/cpu",
                              "gnu-" + ("avx2" if variant == "avx512" else "avx512") + "/nvidia"):
                    with self.assertRaisesRegex(ValueError, "libelpa must resolve"):
                        self.check(target=target, cache=cache, ldd=ldd.replace("gnu-" + variant + "/nvidia", wrong))

    def test_gpu_xc_cannot_silently_use_old_or_wrong_partition_libxc(self):
        with self.assertRaisesRegex(ValueError, "ENABLE_LIBXC_CUDA"):
            self.check(cache=self.cache.replace("ENABLE_LIBXC_CUDA:BOOL=ON", "ENABLE_LIBXC_CUDA:BOOL=OFF"))
        with self.assertRaisesRegex(ValueError, "Libxc_DIR"):
            self.check(cache=self.cache.replace(features.libxc_root("4v100-avx512"), "/old/libxc"))
        with self.assertRaisesRegex(ValueError, "libxc.so must resolve"):
            self.check(ldd=self.ldd.replace(features.libxc_root("4v100-avx512"), features.libxc_root("16v100-avx2")))

    def test_system_elpa_and_packaged_optional_libraries_are_not_interchangeable(self):
        for previous, wrong in (("elpa-2026.02.001", "elpa-2025.06.001"),
                                ("/opt/devtools/nvidia/mp_libs/lib", "/opt/devtools/nvidia/old-sdk/lib"),
                                (str(self.prefix), "/workspace/dependencies")):
            with self.subTest(path=wrong):
                with self.assertRaises(ValueError):
                    self.check(ldd=self.ldd.replace(previous, wrong))
        with self.assertRaises(ValueError):
            self.check(ldd=self.ldd + "\nlibbad.so => not found\n")

    def test_elf_runtime_tags_allow_origin_and_reject_build_or_snapshot_paths(self):
        binary = self.prefix / "bin/abacus"
        valid = "(NEEDED) Shared library: [libnep.so]\n(RUNPATH) Library runpath: [$ORIGIN/../dependencies/nep/lib]"
        self.assertEqual(len(features.check_dynamic(valid, binary, self.prefix)), 2)
        for bad in ("/workspace/build", "/control", "/input/repository", "/home/stardust/sai-hpc-software/controller/sha",
                    "$ORIGIN/../../../../../../../workspace", ""):
                with self.subTest(path=bad):
                    with self.assertRaises(ValueError):
                        features.check_dynamic(f"(RPATH) Library rpath: [{bad}]", binary, self.prefix)
        with self.assertRaises(ValueError):
            features.check_dynamic("(NEEDED) Shared library: [/workspace/libnep.so]", binary, self.prefix)
        with self.assertRaises(ValueError):
            features.check_dynamic("[Requesting program interpreter: /control/ld.so]", binary, self.prefix)

    def test_post_install_probe_and_runtime_env_include_final_prefix_libraries(self):
        build = (ROOT / "controller/abacus_build.sh").read_text()
        entry = (ROOT / "controller/container_entry.sh").read_text()
        self.assertIn('LD_LIBRARY_PATH="$abacus_probe_ld" "$INSTALL_PREFIX/bin/abacus" --info', build)
        self.assertIn('$sai_abacus_prefix/lib:$sai_abacus_prefix/lib64', entry)
        self.assertIn('$sai_abacus_prefix/dependencies/full/lib', entry)

    def test_dependency_archive_members_and_destination_fail_closed(self):
        self.assertIs(deps.checksum, checksum)
        deps.validate_members(["package/include/header.h", "package/"], "package")
        for value in ("../header.h", "/workspace/header.h", "package/../../header.h", "other/header.h"):
            with self.subTest(path=value):
                with self.assertRaises(ValueError):
                    deps.validate_members([value], "package")
        for destination in (Path("/opt/software/expanded"), Path("relative")):
            with self.assertRaisesRegex(ValueError, "build overlay"):
                deps.unpack(Path("/input/abacus-dependencies"), destination, self.lock)

    def test_required_headers_are_nonempty_regular_archive_members(self):
        header = "package/include/RI/physics/LR.h"
        for suffix in (".tar.gz", ".zip"):
            for kind in ("present", "missing", "empty", "directory"):
                with self.subTest(suffix=suffix, kind=kind), tempfile.TemporaryDirectory() as temporary:
                    archive = Path(temporary) / ("package" + suffix)
                    destination = Path(temporary) / "extracted"
                    name = "package/unrelated.h" if kind == "missing" else header
                    data = b"header contents" if kind != "empty" else b""
                    if suffix == ".zip":
                        entry = zipfile.ZipInfo(name + ("/" if kind == "directory" else ""))
                        entry.external_attr = ((stat.S_IFDIR if kind == "directory" else stat.S_IFREG) | 0o644) << 16
                        with zipfile.ZipFile(archive, "w") as stream:
                            stream.writestr(entry, data)
                    else:
                        entry = tarfile.TarInfo(name)
                        entry.size = len(data)
                        if kind == "directory":
                            entry.type, entry.size = tarfile.DIRTYPE, 0
                        with tarfile.open(archive, "w:gz") as stream:
                            stream.addfile(entry, io.BytesIO(data))
                    if kind == "present":
                        deps.extract_archive(archive, destination, "package", ["include/RI/physics/LR.h"])
                        self.assertEqual((destination / header).read_bytes(), data)
                    else:
                        with self.assertRaisesRegex(ValueError, "nonempty regular dependency file"):
                            deps.extract_archive(archive, destination, "package", ["include/RI/physics/LR.h"])
                        self.assertFalse(destination.exists())

    def test_download_cache_is_pinned_shared_and_never_expands_archives(self):
        payload = b"opaque archive bytes; never extract on the host"
        item = dict(file="LibRI.tar.gz", url="https://example.invalid/LibRI.tar.gz",
                    sha256=hashlib.sha256(payload).hexdigest())
        lock = {"archives": [item, dict(file="site-only.tar.gz", sha256="a" * 64)]}
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / "cache"
            start = threading.Barrier(4)
            def populate(_):
                start.wait(timeout=5)
                deps.cache_archives(cache, lock)
            with patch.object(deps, "urlopen", side_effect=lambda *a, **kw: io.BytesIO(payload)) as download, \
                    ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(populate, range(4)))
                deps.cache_archives(cache, lock)
            download.assert_called_once_with(item["url"], timeout=120)
            self.assertEqual((cache / item["file"]).read_bytes(), payload)
            self.assertEqual({path.name for path in cache.iterdir()}, {item["file"], ".archives.lock"})
            self.assertEqual(stat.S_IMODE((cache / item["file"]).stat().st_mode), 0o444)

    def test_download_cache_rejects_bad_contents_and_preserves_existing_files(self):
        item = dict(file="LibRI.tar.gz", url="https://example.invalid/LibRI.tar.gz",
                    sha256=hashlib.sha256(b"expected").hexdigest())
        lock = {"archives": [item]}
        for kind in ("bad-download", "existing-mismatch", "symlink"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                cache = Path(temporary)
                archive = cache / item["file"]
                if kind == "existing-mismatch":
                    archive.write_bytes(b"preserve existing")
                elif kind == "symlink":
                    (cache / "target").write_bytes(b"expected")
                    archive.symlink_to(cache / "target")
                with patch.object(deps, "urlopen", return_value=io.BytesIO(b"wrong")) as download:
                    with self.assertRaisesRegex(ValueError, "checksum mismatch|changed cached dependency"):
                        deps.cache_archives(cache, lock)
                if kind == "bad-download":
                    self.assertFalse(archive.exists())
                    self.assertEqual({path.name for path in cache.iterdir()}, {".archives.lock"})
                else:
                    download.assert_not_called()
                    self.assertEqual(archive.is_symlink(), kind == "symlink")
                    self.assertEqual(archive.read_bytes(), b"expected" if kind == "symlink" else b"preserve existing")

    def test_unpack_selects_update_cache_only_for_url_archives(self):
        items = [dict(file="site.tar.gz", root="site", sha256="a" * 64),
                 dict(file="updated.tar.gz", root="updated", sha256="a" * 64,
                      url="https://example.invalid/update", required_files=["include/RI/physics/LR.h"])]
        source, destination = Path("/input/abacus-dependencies"), Path("/workspace/dependencies")
        with patch.object(Path, "exists", return_value=False), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(Path, "mkdir"), patch.object(Path, "write_text"), \
                patch.object(deps, "checksum", return_value="a" * 64) as digest, \
                patch.object(deps, "extract_archive") as extract:
            deps.unpack(source, destination, {"archives": items})
        self.assertEqual([call.args[0] for call in digest.call_args_list],
                         [source / "site.tar.gz", Path(deps.CACHE_MOUNT) / "updated.tar.gz"])
        self.assertEqual([call.args for call in extract.call_args_list],
                         [(source / "site.tar.gz", destination, "site", ()),
                          (Path(deps.CACHE_MOUNT) / "updated.tar.gz", destination, "updated",
                           ["include/RI/physics/LR.h"])])

    def test_uploaded_cache_source_is_offline_and_hits_do_not_require_reupload(self):
        payload = b"uploaded archive"
        item = dict(file="LibRI.tar.gz", url="https://example.invalid/LibRI.tar.gz",
                    sha256=hashlib.sha256(payload).hexdigest())
        with tempfile.TemporaryDirectory() as temporary, patch.object(deps, "urlopen") as download:
            root = Path(temporary)
            source, cache = root / "input", root / "cache"
            source.mkdir()
            (source / item["file"]).write_bytes(payload)
            deps.cache_archives(cache, {"archives": [item]}, source=source)
            (source / item["file"]).unlink()
            deps.cache_archives(cache, {"archives": [item]}, source=source)
            self.assertEqual((cache / item["file"]).read_bytes(), payload)
            self.assertEqual({path.name for path in cache.iterdir()}, {item["file"], ".archives.lock"})
        download.assert_not_called()

    def test_bad_uploaded_source_never_falls_back_to_network_or_leaves_partial_cache(self):
        item = dict(file="LibRI.tar.gz", url="https://example.invalid/LibRI.tar.gz",
                    sha256=hashlib.sha256(b"expected").hexdigest())
        for kind in ("missing", "mismatch", "symlink"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary, \
                    patch.object(deps, "urlopen") as download:
                root = Path(temporary)
                source, cache = root / "input", root / "cache"
                source.mkdir()
                uploaded = source / item["file"]
                if kind == "mismatch":
                    uploaded.write_bytes(b"wrong")
                elif kind == "symlink":
                    (root / "target").write_bytes(b"expected")
                    uploaded.symlink_to(root / "target")
                with self.assertRaisesRegex(ValueError, "uploaded dependency|checksum mismatch"):
                    deps.cache_archives(cache, {"archives": [item]}, source=source)
                download.assert_not_called()
                self.assertEqual({path.name for path in cache.iterdir()}, {".archives.lock"})

    def test_zip_executable_modes_survive_and_zip_links_are_rejected(self):
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            folder = Path(directory)
            archive = folder / "torch.zip"
            entry = zipfile.ZipInfo("libtorch/bin/torch_shm_manager")
            entry.external_attr = (stat.S_IFREG | 0o755) << 16
            with zipfile.ZipFile(archive, "w") as stream:
                stream.writestr(entry, b"test helper")
            deps.extract_archive(archive, folder / "extracted", "libtorch")
            self.assertTrue(os.access(folder / "extracted/libtorch/bin/torch_shm_manager", os.X_OK))
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            with zipfile.ZipFile(archive, "w") as stream:
                stream.writestr(entry, b"/etc/passwd")
            with self.assertRaisesRegex(ValueError, "zip links"):
                deps.extract_archive(archive, folder / "bad", "libtorch")

    def test_dependency_lock_is_content_pinned_and_build_mount_is_precise_readonly(self):
        self.assertEqual(len(self.lock["archives"]), 8)
        for archive in self.lock["archives"]:
            self.assertRegex(archive["sha256"], r"^[0-9a-f]{64}$")
        args = argparse.Namespace(software="abacus", run_id="test", sha="a" * 40,
                                  version="v1", target="dsprhbm", jobs=8, minutes=60,
                                  overlay_mb=8192, track="development", source_ref="develop")
        with patch.object(controller, "ROOT", Path("/home/test/sai-hpc-software")):
            script = controller.render_job(args)
        mount = self.lock["site_archive_root"] + ":/input/abacus-dependencies:ro"
        self.assertIn(mount, script)
        if any("url" in item for item in self.lock["archives"]):
            self.assertIn(f"/home/test/sai-hpc-software/{deps.ARCHIVE_CACHE}:{deps.CACHE_MOUNT}:ro", script)
        self.assertNotIn("--bind /opt/apps:/opt/apps", script)
        verify = next(line for line in script.splitlines() if "container_entry.sh verify" in line)
        self.assertNotIn("/input/abacus-dependencies", verify)
        self.assertNotIn(deps.CACHE_MOUNT, verify)
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)
        for name in ("abacus_dependencies.py", "abacus_dependencies.sh", "abacus_dependency_lock.json", "abacus_features.py"):
            self.assertIn(name, controller.contract_files("abacus"))

    def test_site_only_dependencies_do_not_create_or_bind_an_update_cache(self):
        lock = dict(self.lock, archives=[item for item in self.lock["archives"] if "url" not in item])
        with tempfile.TemporaryDirectory() as temporary, patch.object(deps, "load_lock", return_value=lock), \
                patch.object(deps, "urlopen") as download:
            cache = Path(temporary) / "unused"
            deps.cache_archives(cache)
            self.assertFalse(cache.exists())
            self.assertEqual(deps.dependency_binds(Path("/home/test/sai-hpc-software")),
                             ((Path(lock["site_archive_root"]), "/input/abacus-dependencies"),))
        download.assert_not_called()

    def test_nep_is_recompiled_with_soname_and_runtime_env_is_prefix_relative(self):
        recipe = (ROOT / "controller/abacus_dependencies.sh").read_text()
        self.assertIn("-march=native -mtune=native", recipe)
        self.assertIn("-DBUILD_SHARED_LIBS=ON", recipe)
        self.assertIn("-DENABLE_NEP=ON", recipe)
        self.assertIn("-DCMAKE_INSTALL_RPATH=$ORIGIN", recipe)
        self.assertNotIn("install/NEP_CPU-main/lib/libnep.so", recipe)
        entry = (ROOT / "controller/container_entry.sh").read_text()
        self.assertIn("BASH_SOURCE[0]", entry)
        self.assertIn('python3 "$INSTALL_PREFIX/share/sai/abacus_features.py"', entry)

    def test_config_package_install_layout_matches_consumed_paths(self):
        recipe = (ROOT / "controller/abacus_dependencies.sh").read_text()
        for package in ("cereal", "rapidjson"):
            configure = recipe.split(f"-B /workspace/dependency-build/{package} \\\n", 1)[1].split("cmake --install", 1)[0]
            self.assertIn("-DCMAKE_INSTALL_LIBDIR=lib", configure)
        for config in ("cereal/lib/cmake/cereal/cerealConfig.cmake",
                       "cereal/lib/cmake/cereal/cerealTargets.cmake",
                       "rapidjson/lib/cmake/RapidJSON/RapidJSONConfig.cmake"):
            self.assertIn(f'test -s "$deps/{config}"', recipe)

    def test_export_permissions_do_not_depend_on_fakeroot_access(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "prefix"
            directory.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, "ordinary users"):
                features.check_public_mode(directory)
            directory.chmod(0o755)
            features.check_public_mode(directory)
            library = directory / "libnep.so"
            library.write_bytes(b"elf fixture")
            for mode in (0o600, 0o700, 0o666):
                library.chmod(mode)
                with self.assertRaisesRegex(ValueError, "ordinary users"):
                    features.check_public_mode(library)
            library.chmod(0o644)
            features.check_public_mode(library)
            with self.assertRaises(ValueError):
                features.check_public_mode(library, executable=True)
            library.chmod(0o755)
            features.check_public_mode(library, executable=True)
        entry = (ROOT / "controller/container_entry.sh").read_text()
        self.assertIn("umask 022", entry)
        self.assertIn('chmod -R a+rX,u+w,go-w "/workspace/export$INSTALL_PREFIX"', entry)
        self.assertNotIn("chmod -R a+rX,u+w,go-w /workspace/export\n", entry)


if __name__ == "__main__":
    unittest.main()
