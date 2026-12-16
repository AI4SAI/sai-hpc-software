"""The pinned beta15 dependency choice never leaks into default/daily recipes."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CONTROL = Path(__file__).resolve().parents[1] / "controller"
sys.path.insert(0, str(CONTROL))
import abacus_features as features
import abacus_dependencies as dependencies
import remote_controller
import software_controller as controller
from delivery_layout import validate_record
from native_module import render_native_fragment
from release_contract import (ABACUS_BETA15_DEPLOYMENT as SELECTION,
                              ABACUS_BETA15_SOURCE as SOURCE,
                              claim_build, make_identity, validate_identity)
import test_abacus_parity as parity

TARGETS = {"dsprhbm": "DSPRHBM", "4v100-avx512": "4V100",
           "16v100-avx2": "16V100", "8v100v0-avx512": "8V100V0"}


def identity(target="4v100-avx512", deployment=SELECTION, **changes):
    fields = dict(software="abacus", track="release", source_ref="v3.11.0-beta15",
                  source_sha=SOURCE, source_version="v3.11.0-beta15",
                  recipe_sha256="b" * 64, target=target, deployment=deployment)
    fields.update(changes)
    return make_identity(**fields)


class DeploymentSelectionTests(unittest.TestCase):
    def test_identity_is_explicit_pinned_and_cannot_alias_default_builds(self):
        default, selected = identity(deployment=None), identity()
        self.assertNotIn("deployment", default)
        self.assertEqual(validate_identity(default), default)
        self.assertEqual(validate_identity(selected), selected)
        self.assertNotEqual(default["install_prefix"], selected["install_prefix"])
        self.assertNotEqual(default["build_id"], selected["build_id"])
        for change in (dict(software="cp2k"), dict(track="development"),
                       dict(source_sha="a" * 40), dict(source_ref="develop"),
                       dict(source_version="v3.11.0-beta14"), dict(target="a100"),
                       dict(deployment="installed-module-auto")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                identity(**change)
        for record in (dict(default, deployment=SELECTION),
                       {k: v for k, v in selected.items() if k != "deployment"}):
            with self.assertRaises(ValueError):
                validate_identity(record)

    def test_release_claims_keep_default_and_selected_dependencies_independent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertTrue(claim_build(root, [identity(deployment=None)], "default")["build"])
            self.assertTrue(claim_build(root, [identity()], "selected")["build"])
            self.assertFalse(claim_build(root, [identity()], "selected-again")["build"])

    def test_submit_freezes_selection_and_rejects_changed_resume_or_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = argparse.Namespace(software="abacus", run_id="selected", sha=SOURCE,
                version="v3.11.0-beta15", target="4v100-avx512", jobs=6, minutes=240,
                overlay_mb=32768, track="release", source_ref="v3.11.0-beta15",
                deployment=SELECTION, resume_run=None, dependencies_run=None)
            with patch.object(controller, "ROOT", root), \
                    patch.object(remote_controller, "require_capacity"), \
                    patch.object(dependencies, "cache_archives"), \
                    patch.object(controller, "call", return_value=argparse.Namespace(stdout="123\n")), \
                    contextlib.redirect_stdout(io.StringIO()):
                controller.submit(args)
                request = json.loads((root / "runs/selected/request.json").read_text())
                frozen = validate_record(request)
                self.assertEqual(frozen["deployment"], SELECTION)
                script = (root / "runs/selected/job.sbatch").read_text()
                self.assertIn(json.dumps(frozen, sort_keys=True, separators=(",", ":")), script)
                subprocess.run(["bash", "-n"], input=script, text=True, check=True)
                with self.assertRaisesRegex(ValueError, "deployment selection"):
                    validate_record(dict(request, deployment=None))
                args.run_id, args.resume_run, args.deployment = "wrong-resume", "selected", None
                with self.assertRaisesRegex(ValueError, "different delivery identity"):
                    controller.submit(args)

    def test_shell_selection_controls_cmake_options_without_availability_inference(self):
        for target, partition in TARGETS.items():
            backend = "cpu" if target == "dsprhbm" else "cuda"
            root = f"/opt/devtools/libxc/7.2.1/{partition}/{backend}-gnu13"
            for selection in ("default", SELECTION):
                with self.subTest(target=target, selection=selection):
                    result = subprocess.check_output(["bash", "-c",
                        'source "$1" "$2" "$3"; printf "%s\\n" "$abacus_libxc_module"; '
                        'printf "<%s>\\n" "${abacus_libxc_options[@]}"',
                        "test", str(CONTROL / "abacus_libxc.sh"), target, selection], text=True,
                        env=dict(os.environ, LIBXC_ROOT="/installed/but/not/selected"))
                    if selection == "default":
                        self.assertEqual(result, "libxc/7.0.0-auto\n<>\n")
                    else:
                        self.assertIn(f"libxc/7.2.1-{backend}-auto\n", result)
                        self.assertIn(f"-DLibxc_DIR={root}/lib/cmake/Libxc", result)
                        self.assertIn("-DENABLE_LIBXC_CUDA=" + ("OFF" if backend == "cpu" else "ON"), result)
        for target, selection in (("a100", SELECTION), ("dsprhbm", "unknown")):
            result = subprocess.run(["bash", "-c", 'source "$1" "$2" "$3"', "test",
                str(CONTROL / "abacus_libxc.sh"), target, selection], capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_environment_keeps_default_abacus_and_cp2k_on_old_libxc(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            text = (CONTROL / "environment.sh").read_text().replace("source /etc/profile.d/lmod.sh", ":")
            (root / "environment.sh").write_text(text)
            shutil.copyfile(CONTROL / "abacus_libxc.sh", root / "abacus_libxc.sh")
            setup = '''module() {
  printf 'MODULE %s\\n' "$*"
  case "$*" in
    *libxc/7.2.1-cpu-auto*) export LIBXC_ROOT=/opt/devtools/libxc/7.2.1/DSPRHBM/cpu-gnu13 ;;
    *libxc/7.0.0-auto*) export LIBXC_ROOT=/opt/devtools/libxc/libxc-7.0.0-avx512 ;;
  esac
  export ELPA_ROOT=/opt/devtools/elpa/elpa-2026.02.001-2603-gnu-avx512/cpu
}
grep() { return 0; }
source "$1" dsprhbm "$2" "$3"
'''
            for software, selection, expected in (("abacus", "default", "7.0.0-auto"),
                    ("cp2k", "default", "7.0.0-auto"), ("abacus", SELECTION, "7.2.1-cpu-auto")):
                result = subprocess.check_output(["bash", "-c", setup, "test",
                    str(root / "environment.sh"), software, selection], text=True)
                self.assertIn("libxc/" + expected, result)
                self.assertNotIn("libxc/7.2.1-cuda-auto", result)
            result = subprocess.run(["bash", "-c", setup, "test",
                str(root / "environment.sh"), "cp2k", SELECTION], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b"MODULE", result.stdout)

    def test_native_inventory_and_module_record_exact_partition_libxc(self):
        for target, partition in TARGETS.items():
            for selection in (None, SELECTION):
                with self.subTest(target=target, selection=selection):
                    selected = identity(target, selection)
                    environment = features.expected_roots(selected)
                    module = features.libxc_module(target, selection)
                    modules = [module if name == "libxc/7.0.0-auto" else name for name in features.MODULES]
                    modules += ["nvhpc/26.3-gnu-cuda12-tuned",
                                "gcc/13.3.0" if target == "dsprhbm" else "nvmplibs/26.7-tmp"]
                    loader = "libxc.so.15 => " + environment["LIBXC_ROOT"] + "/lib/libxc.so.15"
                    entry = features.make_entry(selected, environment, modules, loader)
                    self.assertEqual(entry["identity"], selected)
                    self.assertIn(module, render_native_fragment(entry))
                    self.assertLess(entry["runtime"]["modules"].index(module),
                                    entry["runtime"]["modules"].index("cuda/12.9.1"))
                    if selection:
                        self.assertIn("/" + partition + "/", environment["LIBXC_ROOT"])
                        with self.assertRaisesRegex(ValueError, "does not match"):
                            features.make_entry(selected, dict(environment, LIBXC_ROOT="/old/libxc"), modules, loader)
                        with self.assertRaisesRegex(ValueError, "not actually loaded"):
                            features.make_entry(selected, environment, [m for m in modules if m != module], loader)
                        with self.assertRaisesRegex(ValueError, "unrecorded"):
                            features.make_entry(selected, environment, modules,
                                "libxc.so.15 => /opt/devtools/libxc/libxc-7.0.0-avx512/lib/libxc.so.15")
                    else:
                        self.assertIn("libxc-7.0.0-", environment["LIBXC_ROOT"])

    def test_feature_gates_require_selected_root_backend_and_actual_loader(self):
        fixture = parity.ParityTests()
        fixture.setUp()
        for target in TARGETS:
            selected_root = features.libxc_root(target, SELECTION)
            cache = fixture.cache + "\nLibxc_DIR:PATH=" + selected_root + "/lib/cmake/Libxc"
            cache += "\nENABLE_LIBXC_CUDA:BOOL=" + ("OFF" if target == "dsprhbm" else "ON")
            if target == "dsprhbm":
                cache = cache.replace("USE_CUDA:BOOL=ON", "USE_CUDA:BOOL=OFF")
            loader = fixture.ldd.replace(features.elpa_root("4v100-avx512"), features.elpa_root(target))
            loader += "\nlibxc.so.15 => " + selected_root + "/lib/libxc.so.15"
            def check(value=cache, libraries=loader):
                return features.check_features(fixture.info, value, libraries, target,
                    fixture.prefix, fixture.lock, deployment=SELECTION)
            with self.subTest(target=target):
                check()
                with self.assertRaisesRegex(ValueError, "ENABLE_LIBXC_CUDA"):
                    check(cache.replace("ENABLE_LIBXC_CUDA:BOOL=", "REMOVED:BOOL="))
                with self.assertRaisesRegex(ValueError, "Libxc_DIR"):
                    check(cache.replace(selected_root, "/wrong/libxc"))
                with self.assertRaisesRegex(ValueError, "libxc.so must resolve"):
                    check(libraries=loader.replace(selected_root, "/wrong/libxc"))
        # Generic beta15 and daily sources retain the original optional-feature gates.
        fixture.check()


if __name__ == "__main__":
    unittest.main()
