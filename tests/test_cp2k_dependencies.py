"""Check dependency source selection and the runner's verified archive cache."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
import cp2k_spack


class CP2KDependencyVersionTests(unittest.TestCase):
    def test_missing_toolchain_fields_stops_before_cmake(self):
        cases = {
            "missing-checksum": 'tblite_ver="0.9.0"\n',
            "missing-version": "# No dependency version was selected.\n",
            "missing-toolchain": None,
        }
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        for name, toolchain_text in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory(dir=parent) as directory:
                root = Path(directory)
                source = root / "source"
                toolchain = source / "tools/toolchain/scripts/stage8/install_tblite.sh"
                toolchain.parent.mkdir(parents=True)
                if toolchain_text is not None:
                    toolchain.write_text(toolchain_text)
                result = subprocess.run(
                    ['bash', ROOT / 'controller/cp2k_dependencies.sh',
                     root / 'work', root / 'prefix', source, root / 'updates'],
                    capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('tblite', result.stderr)
                self.assertFalse((root / 'work').exists())


class CP2KDependencyArchiveTests(unittest.TestCase):
    def test_staging_tracks_only_the_pinned_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            def git(*args):
                return subprocess.check_output(['git', '-C', directory, '-c', 'user.name=Fixture',
                    '-c', 'user.email=fixture@example.org', *args], text=True).strip()

            git('init', '-q')
            scripts = repo / 'tools/toolchain/scripts/stage1'
            scripts.mkdir(parents=True)
            expected = {}
            for name, suffix in cp2k_spack.ARCHIVES.items():
                version = 'a9fcf8c' if name == 'libxs' else '9.9.9'
                digest = hashlib.sha256(name.encode()).hexdigest()
                (scripts / f'install_{name}.sh').write_text(
                    f'{name}_ver="{version}"\n{name}_sha256="{digest}"\n')
                expected[f'{name}-{version}.{suffix}'] = digest
            git('add', '.')
            git('commit', '-qm', 'new pins')
            commit = git('rev-parse', 'HEAD')
            version, digest = cp2k_spack.SITE_LIBXC
            (scripts / 'install_libxc.sh').write_text(f'libxc_ver={version}\nlibxc_sha256={digest}\n')
            git('commit', '-qam', 'site library')
            self.assertEqual(dict(cp2k_spack.source_updates(repo, commit)), expected)
            del expected['libxc-9.9.9.tar.bz2']
            self.assertEqual(dict(cp2k_spack.source_updates(repo, git('rev-parse', 'HEAD'))), expected)

    def test_new_source_and_old_cache_use_the_declared_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            for version in ('7.0.0', '7.1.2', '7.2.1', '7.2.2', '8.1.3'):
                archive = Path(directory) / f'libxc-{version}.tar.bz2'
                content = version.encode()
                digest = hashlib.sha256(content).hexdigest()
                archive.write_bytes(b'damaged')
                with patch('time.sleep'), patch('urllib.request.urlopen',
                        side_effect=[TimeoutError(), io.BytesIO(content)]) as download:
                    cp2k_spack.cache_source_update(archive, digest)
                    self.assertIn(f'libxc/-/archive/{version}/', download.call_args_list[0].args[0])
                    self.assertIn('www.cp2k.org', download.call_args.args[0])
                    self.assertEqual(archive.read_bytes(), content)
                    cp2k_spack.cache_source_update(archive, digest)
                    self.assertEqual(download.call_count, 2)
                with patch('urllib.request.urlopen', return_value=io.BytesIO(b'wrong')):
                    with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                        cp2k_spack.cache_source_update(archive, 'f' * 64)
                self.assertEqual(archive.read_bytes(), content)

    def test_bad_bundle_stops_before_extraction(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage = root / 'tools/toolchain/scripts/stage8'
            stage.mkdir(parents=True)
            (stage / 'install_tblite.sh').write_text('tblite_ver="0.9.0"\ntblite_sha256="' + 'f'*64 + '"\n')
            (root / 'tblite-0.9.0.tar.xz').write_bytes(b'corrupt')
            result = subprocess.run(['bash', ROOT / 'controller/cp2k_dependencies.sh',
                                     root / 'work', root / 'prefix', root, root], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / 'work/tblite-source').exists())


class CP2KLibxsSelectionTests(unittest.TestCase):
    def test_paired_release_requires_unambiguous_pins_and_intact_stream(self):
        stream = self.source / "tools/toolchain/scripts/moved/install_libxstream.sh"
        stream.parent.mkdir()
        digest = "e" * 64
        stream.write_text(f'libxstream_ver="2.0.0"\nlibxstream_sha256="{digest}"\n')
        updates = self.root / "updates"
        updates.mkdir()
        (updates / "libxstream-2.0.0.tar.gz").write_bytes(b"corrupt")
        pin = "f" * 64
        result = self.run_helper("2.0.0", pin)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("libxstream-2.0.0.tar.gz", result.stdout)
        for extra in ('libxs_ver="2.0.0"', 'libxs_sha256=$(false)'):
            result = self.run_helper("2.0.0", pin, extra)
            self.assertIn("ambiguous", result.stderr)
        self.assertFalse((self.root / "work").exists())

    def setUp(self):
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.toolchain = self.source / "tools/toolchain/scripts/stage4/install_libxs.sh"
        self.toolchain.parent.mkdir(parents=True)

    def run_helper(self, version, checksum, declaration=""):
        self.toolchain.write_text(
            f'libxs_ver="{version}"\nlibxs_sha256="{checksum}"\n{declaration}')
        return subprocess.run(
            ["bash", str(ROOT / "controller/cp2k_libxs.sh"), str(self.source),
             str(self.root / "cache"), str(self.root / "updates"),
             str(self.root / "work"), str(self.root / "prefix")],
            capture_output=True, text=True, timeout=10)

    def test_source_declaration_selects_release_or_updated_archive_without_fallback(self):
        for version in ("1.0.0", "930a2c4", "cc9188a", "de26d29", "2.1.0"):
            with self.subTest(version=version):
                result = self.run_helper(version, "a" * 64)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"libxs-{version}.tar.gz", result.stderr)
                self.assertFalse((self.root / "work").exists())

    def test_malformed_declaration_is_rejected(self):
        for version, checksum in (("a/b", "f" * 64), ("$(false)", "a" * 64), ("1.0.0", "g" * 64), ("", "")):
            with self.subTest(version=version):
                result = self.run_helper(version, checksum)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.root / "work").exists())

    def test_intermediate_development_cannot_drop_declared_jit_repair(self):
        result = self.run_helper(
            "1.0.0", "de26f50cb986a2f0e4f92c0eb489d40a44f7e4c5acd22751a6cfa2829dabd04d",
            'patch -p1 < "libxs-${libxs_ver}-jit-handle.patch"\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing LIBXS patch", result.stderr)
        self.assertFalse((self.root / "work").exists())

    def test_development_rejects_damaged_archive_before_extraction(self):
        updates = self.root / "updates"
        updates.mkdir()
        (updates / "libxs-cc9188a.tar.gz").write_bytes(b"damaged archive")
        result = self.run_helper("cc9188a", "a" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "work").exists())


class CP2KLibxcSelectionTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / ".test-work"
        parent.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.toolchain = self.source / "tools/toolchain/scripts/changed stage/install_libxc.sh"
        self.toolchain.parent.mkdir(parents=True)
        binaries = self.root / "bin"
        binaries.mkdir()
        cmake = binaries / "cmake"
        cmake.write_text('#!/bin/sh\nprintf called > "$CMAKE_SENTINEL"\nexit 91\n')
        cmake.chmod(0o755)
        self.marker = self.root / "cmake-called"
        self.site = self.root / "site-libxc"
        config = self.site / "lib/cmake/Libxc"
        config.mkdir(parents=True)
        (config / "LibxcConfig.cmake").touch()
        (config / "LibxcConfigVersion.cmake").write_text('set(PACKAGE_VERSION "7.0.0")\n')
        self.environment = dict(os.environ, PATH=str(binaries) + os.pathsep + os.environ["PATH"],
                                CMAKE_SENTINEL=str(self.marker), LIBXC_ROOT=str(self.site))

    def run_helper(self, version, checksum, *, accel="CUDA", architecture="70"):
        self.toolchain.write_text(f'libxc_ver="{version}"\nlibxc_sha256="{checksum}"\n')
        return subprocess.run(
            ["bash", str(ROOT / "controller/cp2k_libxc.sh"), str(self.source),
             str(self.root / "updates"), str(self.root / "work"),
             str(self.root / "private-libxc"), accel, architecture],
            env=self.environment, capture_output=True, text=True, timeout=10)

    def test_accepted_release_keeps_site_libxc_without_build_or_download(self):
        result = self.run_helper("7.0.0", "e9ae69f8966d8de6b7585abd9fab588794ada1fab8f689337959a35abbf9527d")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.root / "private-libxc").exists())
        self.assertIn(str(self.site), (self.root / "work/environment.sh").read_text())

    def test_other_sources_or_changed_checksum_cannot_silently_use_old_site(self):
        for version, checksum in (("7.0.0", "e" * 64), ("7.2.2", "1" * 63),
                                  ("7.1.2", "z" * 64), ("", "")):
            with self.subTest(version=version, checksum=checksum):
                result = self.run_helper(version, checksum)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.marker.exists())
                self.assertFalse((self.root / "work/environment.sh").exists())

    def test_development_rejects_damaged_archive_before_cmake(self):
        updates = self.root / "updates"
        updates.mkdir()
        for version in ("7.1.2", "7.2.1", "7.2.2", "8.0.1"):
            name = f"libxc-{version}.tar.bz2"
            checksum = hashlib.sha256(version.encode()).hexdigest()
            with self.subTest(version=version):
                (updates / name).write_bytes(b"damaged archive")
                result = self.run_helper(version, checksum)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("unsupported or missing", result.stderr)
                self.assertIn(name, result.stdout + result.stderr)
                self.assertFalse(self.marker.exists())
                self.assertFalse((self.root / "work/environment.sh").exists())

    def test_release_rejects_replaced_site_version(self):
        (self.site / "lib/cmake/Libxc/LibxcConfigVersion.cmake").write_text(
            'set(PACKAGE_VERSION "6.2.2")\n')
        result = self.run_helper("7.0.0", "e9ae69f8966d8de6b7585abd9fab588794ada1fab8f689337959a35abbf9527d")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.root / "work/environment.sh").exists())


if __name__ == "__main__":
    unittest.main()
