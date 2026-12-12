"""Offline Tcl, modulecmd, and installer tests for the CUDA driver compatibility guard."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_PATH = ROOT / 'deployment/cuda-driver-guard/install.py'
SPARSE_SOLVER_PATH = ROOT / 'deployment/sparse-direct-solvers/install.py'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GUARD = load_module('cuda_driver_guard_install', INSTALLER_PATH)


def sample_cuda_module(version):
    return (
        '#%Module1.0\n'
        f'module-whatis "CUDA Toolkit {version}"\n'
        'proc ModulesHelp {} {\n'
        f'    puts stderr "CUDA Toolkit {version} at /opt/devtools/nvidia/cuda-{version}"\n'
        '}\n'
        'if {[module-info mode help] || [module-info mode whatis]} {return}\n'
        'conflict cuda\n'
        f'setenv CUDA_HOME /opt/devtools/nvidia/cuda-{version}\n'
        f'prepend-path PATH /opt/devtools/nvidia/cuda-{version}/bin\n'
    )


def tcl_harness(module_path, *, mode='load', modname='cuda/12.6.3', sysfs_target=None, procfs_target=None):
    """Evaluate a Tcl modulefile verbatim in tclsh while redirecting only the two kernel paths."""
    def q(value):
        return GUARD.tcl_quote(str(value))

    sysfs_map = q(sysfs_target) if sysfs_target is not None else '""'
    procfs_map = q(procfs_target) if procfs_target is not None else '""'
    return '\n'.join([
        f'set __mode {q(mode)}',
        f'set __modname {q(modname)}',
        f'set ModulesCurrentModulefile {q(module_path)}',
        f'set __map_sysfs {sysfs_map}',
        f'set __map_procfs {procfs_map}',
        'rename file __orig_file',
        'rename open __orig_open',
        'proc __remap {p} {',
        '    global __map_sysfs __map_procfs',
        '    if {$p eq "/sys/module/nvidia/version"} {return $__map_sysfs}',
        '    if {$p eq "/proc/driver/nvidia/version"} {return $__map_procfs}',
        '    return $p',
        '}',
        'proc file {sub args} {',
        '    if {$sub in {isfile readable exists}} {',
        '        set target [__remap [lindex $args 0]]',
        '        if {$target eq ""} {return 0}',
        '        return [__orig_file $sub $target]',
        '    }',
        '    return [__orig_file $sub {*}$args]',
        '}',
        'proc open {name args} {',
        '    set target [__remap $name]',
        '    if {$target eq ""} {error "no such file: $name"}',
        '    return [__orig_open $target {*}$args]',
        '}',
        'proc module-info {what args} {',
        '    global __mode __modname',
        '    if {$what eq "mode"} {',
        '        if {[llength $args] == 0} {return $__mode}',
        '        return [expr {$__mode eq [lindex $args 0]}]',
        '    }',
        '    if {$what eq "name"} {return $__modname}',
        '    error "unexpected module-info $what $args"',
        '}',
        'proc module-whatis {text} {puts "WHATIS $text"}',
        'proc conflict {name} {puts "CONFLICT $name"}',
        'proc setenv {key val} {puts "SETENV $key=$val"}',
        'proc prepend-path {key val} {puts "PREPEND $key=$val"}',
        'proc append-path {key val} {puts "APPEND $key=$val"}',
        f'source {q(module_path)}',
        'set leaked [info vars sai_cuda_guard_*]',
        'if {[llength $leaked] > 0} {error "leaked guard variables: $leaked"}',
        'if {$__mode eq "help" && [llength [info procs ModulesHelp]]} {ModulesHelp}',
        '',
    ])


@unittest.skipUnless(shutil.which('tclsh'), 'tclsh is required for Tcl module evaluation')
class CudaDriverGuardTclTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='sai-cuda-guard-tcl-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.mod_dir = self.root / 'modules/cuda'
        self.mod_dir.mkdir(parents=True)
        for ver in ('11.8', '12.4', '12.4.1', '12.6.3', '12.9.1'):
            path = self.mod_dir / ver
            path.write_text(sample_cuda_module(ver), encoding='utf-8')
            path.chmod(0o644)
        self.sysfs = self.root / 'sysfs_nvidia_version'
        self.procfs = self.root / 'procfs_nvidia_version'

    def guard_module(self, version, **kwargs):
        path = self.mod_dir / version
        block = GUARD.render_guard_block(version, **kwargs)
        path.write_text(GUARD.apply_guard(path.read_text(encoding='utf-8'), block), encoding='utf-8')
        return path

    def eval_tcl(self, version, *, mode='load', sysfs_text=None, procfs_text=None, env_extra=None):
        sysfs_target = None
        if sysfs_text is not None:
            self.sysfs.write_text(sysfs_text, encoding='utf-8')
            sysfs_target = self.sysfs
        procfs_target = None
        if procfs_text is not None:
            self.procfs.write_text(procfs_text, encoding='utf-8')
            procfs_target = self.procfs
        env = dict(os.environ)
        env.pop('SAI_CUDA_DRIVER_CHECK', None)
        if env_extra:
            env.update(env_extra)
        script = tcl_harness(
            self.mod_dir / version,
            mode=mode,
            modname=f'cuda/{version}',
            sysfs_target=sysfs_target,
            procfs_target=procfs_target,
        )
        script_path = self.root / 'eval_harness.tcl'
        script_path.write_text(script, encoding='utf-8')
        return subprocess.run(
            [shutil.which('tclsh'), str(script_path)],
            env=env,
            text=True,
            capture_output=True,
        )

    def test_v100_r550_blocks_cuda_12_6_3_and_recommends_12_4_1(self):
        self.guard_module('12.6.3')
        result = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('SETENV CUDA_HOME', result.stdout)
        self.assertIn('cuda/12.6.3 requires NVIDIA driver >= 560.35.05', result.stderr)
        self.assertIn('CUDA 12.6 / PTX 8.5', result.stderr)
        self.assertIn('driver 550.163.01 (native max CUDA 12.4 / PTX 8.4)', result.stderr)
        self.assertIn('CUDA_ERROR_UNSUPPORTED_PTX_VERSION', result.stderr)
        self.assertIn('Compatible module on this node: module load cuda/12.4.1', result.stderr)
        self.assertIn('SAI_CUDA_DRIVER_CHECK=warn', result.stderr)

    def test_v100_r550_allows_cuda_12_4_1_silently(self):
        self.guard_module('12.4.1')
        result = self.eval_tcl('12.4.1', sysfs_text='550.163.01\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.4.1', result.stdout)

    def test_560_and_newer_drivers_allow_cuda_12_6_3_silently(self):
        self.guard_module('12.6.3')
        for driver in ('560.35.05', '560.35.06', '570.26', '570.124.06',
                       '575.57.08', '580.196.11', '590.48.01', '610.57.04'):
            with self.subTest(driver=driver):
                result = self.eval_tcl('12.6.3', sysfs_text=driver + '\n')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, '')
                self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', result.stdout)

    def test_driver_threshold_and_leading_zero_octal_boundaries(self):
        self.guard_module('12.6.3')
        # 560.28.03 (CUDA 12.6 GA) and 560.35.04 are below 12.6.3's 560.35.05.
        for driver in ('560.28.03', '560.35.04', '550.08.09', '555.09.08'):
            with self.subTest(driver=driver):
                result = self.eval_tcl('12.6.3', sysfs_text=driver + '\n')
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('octal', result.stderr.lower())
        # Leading zero >= threshold parses as decimal without Tcl octal errors.
        ok = self.eval_tcl('12.6.3', sysfs_text='560.35.08\n')
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_procfs_fallback_for_proprietary_and_open_kernel_modules(self):
        self.guard_module('12.6.3')
        proprietary = (
            'NVRM version: NVIDIA UNIX x86_64 Kernel Module  550.163.01  Tue Apr  8 12:00:00 UTC 2025\n'
            'GCC version:  gcc version 13.3.0 (Ubuntu 13.3.0-6ubuntu2~24.04)\n'
        )
        blocked = self.eval_tcl('12.6.3', procfs_text=proprietary)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('driver 550.163.01', blocked.stderr)
        open_rm = (
            'NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  580.196.11  Release Build\n'
            'GCC version:  gcc version 13.3.0\n'
        )
        allowed = self.eval_tcl('12.6.3', procfs_text=open_rm)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', allowed.stdout)

    def test_cpu_or_login_node_without_nvidia_driver_loads_cleanly(self):
        self.guard_module('12.6.3')
        result = self.eval_tcl('12.6.3')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', result.stdout)

    def test_non_load_modes_never_block_or_warn_on_r550(self):
        self.guard_module('12.6.3')
        for mode in ('show', 'display', 'help', 'whatis', 'remove', 'test'):
            with self.subTest(mode=mode):
                result = self.eval_tcl('12.6.3', mode=mode, sysfs_text='550.163.01\n')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('CUDA_ERROR_UNSUPPORTED_PTX_VERSION', result.stderr)
                if mode == 'help':
                    self.assertIn('/opt/devtools/nvidia/cuda-12.6.3', result.stderr)
                elif mode == 'whatis':
                    self.assertIn('WHATIS CUDA Toolkit 12.6.3', result.stdout)

    def test_env_overrides_and_warn_policy(self):
        self.guard_module('12.6.3', policy='block')
        warned = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n',
                               env_extra={'SAI_CUDA_DRIVER_CHECK': 'warn'})
        self.assertEqual(warned.returncode, 0, warned.stderr)
        self.assertIn('WARNING: cuda/12.6.3 requires NVIDIA driver >= 560.35.05', warned.stderr)
        self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', warned.stdout)

        disabled = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n',
                                 env_extra={'SAI_CUDA_DRIVER_CHECK': 'off'})
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        self.assertEqual(disabled.stderr, '')
        self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', disabled.stdout)

        invalid = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n',
                                env_extra={'SAI_CUDA_DRIVER_CHECK': 'bogus'})
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn('Ignoring invalid SAI_CUDA_DRIVER_CHECK=bogus', invalid.stderr)

        # Warn-policy module warns by default and can be escalated with SAI_CUDA_DRIVER_CHECK=block.
        self.guard_module('12.9.1', policy='warn')
        soft = self.eval_tcl('12.9.1', sysfs_text='550.163.01\n')
        self.assertEqual(soft.returncode, 0, soft.stderr)
        self.assertIn('WARNING: cuda/12.9.1 requires NVIDIA driver >= 575.57.08', soft.stderr)
        self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.9.1', soft.stdout)

        strict = self.eval_tcl('12.9.1', sysfs_text='550.163.01\n',
                               env_extra={'SAI_CUDA_DRIVER_CHECK': 'block'})
        self.assertNotEqual(strict.returncode, 0)
        self.assertNotIn('SETENV CUDA_HOME', strict.stdout)

    def test_explicit_compat_dir_requires_both_libraries_and_major_floor(self):
        compat = self.root / 'compat-12.6'
        compat.mkdir()
        self.guard_module('12.6.3', compat_dir=str(compat))
        # Missing libraries -> still blocks.
        missing = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n')
        self.assertNotEqual(missing.returncode, 0)
        (compat / 'libcuda.so.1').write_bytes(b'stub')
        one_only = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n')
        self.assertNotEqual(one_only.returncode, 0)
        # Both libraries present on R550 (>= 525.60.13 CUDA 12 floor) -> passes.
        (compat / 'libnvidia-ptxjitcompiler.so.1').write_bytes(b'stub')
        ok = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n')
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(ok.stderr, '')
        # Driver below CUDA 12 forward-compat floor (520.61.05 < 525.60.13) -> still blocks.
        too_old = self.eval_tcl('12.6.3', sysfs_text='520.61.05\n')
        self.assertNotEqual(too_old.returncode, 0)

    def test_dynamic_sibling_discovery_handles_lua_broken_links_and_empty_dir(self):
        # Remove Tcl 12.4/12.4.1 and expose 12.4.1.lua plus a broken 12.3 link and hidden file.
        (self.mod_dir / '12.4').unlink()
        (self.mod_dir / '12.4.1').unlink()
        (self.mod_dir / '12.4.1.lua').write_text('-- lua fixture\n', encoding='utf-8')
        (self.mod_dir / '12.3').symlink_to(self.root / 'does-not-exist')
        (self.mod_dir / '.version').write_text('#%Module1.0\n', encoding='utf-8')
        self.guard_module('12.6.3')
        lua_rec = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n')
        self.assertNotEqual(lua_rec.returncode, 0)
        self.assertIn('Compatible module on this node: module load cuda/12.4.1', lua_rec.stderr)

        # When driver is 550.54.14 (< 12.4.1's 550.54.15), 12.4.1 is not falsely recommended; falls to 11.8.
        borderline = self.eval_tcl('12.6.3', sysfs_text='550.54.14\n')
        self.assertNotEqual(borderline.returncode, 0)
        self.assertIn('Compatible module on this node: module load cuda/11.8', borderline.stderr)

        # When no compatible sibling exists, emit generic advice without inventing a module name.
        (self.mod_dir / '12.4.1.lua').unlink()
        (self.mod_dir / '11.8').unlink()
        no_sibling = self.eval_tcl('12.6.3', sysfs_text='550.163.01\n')
        self.assertNotEqual(no_sibling.returncode, 0)
        self.assertNotIn('module load cuda/', no_sibling.stderr)
        self.assertIn('Use a module compatible with CUDA 12.4 / PTX 8.4 on this node.', no_sibling.stderr)

    def test_exact_update_thresholds_shared_between_guard_and_recommender(self):
        # Verify Table 3 update-release thresholds match in both guard and recommender.
        for ver, expected_drv in (
            ('12.2', '535.54.03'),
            ('12.2.1', '535.86.09'),
            ('12.2.2', '535.104.05'),
            ('12.3.1', '545.23.08'),
            ('12.3.2', '545.23.08'),
            ('12.8.2', '570.211.01'),
            ('12.9.2', '575.57.08'),
            ('13.1', '590.44.01'),
        ):
            with self.subTest(ver=ver):
                drv, _ = GUARD.requirement_for(ver)
                self.assertEqual(drv, expected_drv)

        # Unknown update release must not silently fall back to GA driver threshold.
        with self.assertRaisesRegex(ValueError, 'no built-in NVIDIA minimum driver'):
            GUARD.requirement_for('12.2.9')

        # Put 12.2.1 and 12.2.9 alongside 11.8 in mod_dir; remove 12.4/12.4.1.
        (self.mod_dir / '12.4').unlink()
        (self.mod_dir / '12.4.1').unlink()
        for ver in ('12.2.1', '12.2.9'):
            p = self.mod_dir / ver
            p.write_text(sample_cuda_module(ver), encoding='utf-8')
            p.chmod(0o644)
        self.guard_module('12.2.1')
        self.guard_module('12.6.3')

        # Driver 535.80 is >= 12.2 GA (535.54.03) but < 12.2.1 (535.86.09):
        # 12.2.1 must be blocked AND must NOT be recommended when loading 12.6.3.
        blocked_1221 = self.eval_tcl('12.2.1', sysfs_text='535.80\n')
        self.assertNotEqual(blocked_1221.returncode, 0)
        self.assertIn('cuda/12.2.1 requires NVIDIA driver >= 535.86.09', blocked_1221.stderr)
        self.assertIn('Compatible module on this node: module load cuda/11.8', blocked_1221.stderr)

        rec_535_80 = self.eval_tcl('12.6.3', sysfs_text='535.80\n')
        self.assertNotEqual(rec_535_80.returncode, 0)
        self.assertNotIn('module load cuda/12.2.1', rec_535_80.stderr)
        self.assertNotIn('module load cuda/12.2.9', rec_535_80.stderr)
        self.assertIn('Compatible module on this node: module load cuda/11.8', rec_535_80.stderr)

        # Driver 535.86.09 satisfies 12.2.1: allowed silently AND recommended by 12.6.3.
        ok_1221 = self.eval_tcl('12.2.1', sysfs_text='535.86.09\n')
        self.assertEqual(ok_1221.returncode, 0, ok_1221.stderr)
        rec_535_86 = self.eval_tcl('12.6.3', sysfs_text='535.86.09\n')
        self.assertNotEqual(rec_535_86.returncode, 0)
        self.assertIn('Compatible module on this node: module load cuda/12.2.1', rec_535_86.stderr)

        # Symlink alias 12.4 -> 12.4.1 must inherit 12.4.1's 550.54.15 threshold in recommender.
        p1241 = self.mod_dir / '12.4.1'
        p1241.write_text(sample_cuda_module('12.4.1'), encoding='utf-8')
        p1241.chmod(0o644)
        (self.mod_dir / '12.4').symlink_to('12.4.1')
        rec_550_14 = self.eval_tcl('12.6.3', sysfs_text='550.54.14\n')
        self.assertNotEqual(rec_550_14.returncode, 0)
        self.assertNotIn('module load cuda/12.4', rec_550_14.stderr)
        self.assertIn('Compatible module on this node: module load cuda/12.2.1', rec_550_14.stderr)
        rec_550_15 = self.eval_tcl('12.6.3', sysfs_text='550.54.15\n')
        self.assertNotEqual(rec_550_15.returncode, 0)
        self.assertIn('Compatible module on this node: module load cuda/12.4.1', rec_550_15.stderr)

    def test_compat_dir_rejects_non_cuda_12_major_versions(self):
        compat = self.root / 'compat-13'
        compat.mkdir()
        for unsupported_ver in ('11.8', '13.0', '13.1'):
            with self.subTest(ver=unsupported_ver), self.assertRaisesRegex(
                ValueError, '--compat-dir is only supported for CUDA major'
            ):
                GUARD.render_guard_block(unsupported_ver, compat_dir=str(compat))


@unittest.skipUnless(shutil.which('modulecmd'), 'modulecmd is optional on CI runners')
class CudaDriverGuardModulecmdTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='sai-cuda-guard-mcmd-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.mod_root = self.root / 'modulefiles'
        self.cuda_dir = self.mod_root / 'cuda'
        self.cuda_dir.mkdir(parents=True)
        for ver in ('12.4.1', '12.6.3'):
            path = self.cuda_dir / ver
            path.write_text(sample_cuda_module(ver), encoding='utf-8')
            path.chmod(0o644)
        self.sysfs = self.root / 'sysfs_version'
        self.procfs = self.root / 'procfs_version'
        with redirect_stdout(io.StringIO()):
            GUARD.run_action(
                'install',
                module_dir=self.cuda_dir,
                backup_dir=self.root / 'backups',
                driver_version_files=(str(self.sysfs), str(self.procfs)),
            )

    def run_modulecmd(self, *args, env_extra=None):
        env = dict(os.environ, MODULEPATH=str(self.mod_root), MODULES_PAGER='cat')
        for key in ('LOADEDMODULES', '_LMFILES_', 'SAI_CUDA_DRIVER_CHECK', 'CUDA_HOME'):
            env.pop(key, None)
        if env_extra:
            env.update(env_extra)
        # Evaluate through bash just like the real `module` shell function so
        # `test 0 = 1;` emitted by modulecmd propagates non-zero exit status.
        shell = (
            'out=$("$1" sh "${@:2}"); '
            'eval "$out"; '
            'rc=$?; '
            'printf "CUDA_HOME=%s\\n" "${CUDA_HOME:-}"; '
            'exit "$rc"'
        )
        return subprocess.run(
            ['bash', '-c', shell, 'bash', shutil.which('modulecmd'), *args],
            env=env,
            text=True,
            capture_output=True,
        )

    def test_cr_header_preserves_modulecmd_body_behavior(self):
        path = self.cuda_dir / '12.6.3'
        original = b'#%Module1.0\rsetenv CUDA_HOME /example\n'
        path.write_bytes(original)
        before = self.run_modulecmd('load', 'cuda/12.6.3')
        self.assertEqual(before.returncode, 0, before.stderr)
        block = GUARD.render_guard_block('12.6.3', driver_version_files=(str(self.sysfs), str(self.procfs)))
        path.write_bytes(GUARD.apply_guard(original.decode(), block).encode())
        after = self.run_modulecmd('load', 'cuda/12.6.3')
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(after.stdout, before.stdout)

    def test_real_modulecmd_blocks_on_550_and_loads_on_590_and_cpu(self):
        self.sysfs.write_text('550.163.01\n', encoding='utf-8')
        blocked = self.run_modulecmd('load', 'cuda/12.6.3')
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('module load cuda/12.4.1', blocked.stderr)
        self.assertIn('CUDA_HOME=\n', blocked.stdout)

        ok_124 = self.run_modulecmd('load', 'cuda/12.4.1')
        self.assertEqual(ok_124.returncode, 0, ok_124.stderr)
        self.assertIn('CUDA_HOME=/opt/devtools/nvidia/cuda-12.4.1', ok_124.stdout)

        warned = self.run_modulecmd('load', 'cuda/12.6.3', env_extra={'SAI_CUDA_DRIVER_CHECK': 'warn'})
        self.assertEqual(warned.returncode, 0, warned.stderr)
        self.assertIn('WARNING: cuda/12.6.3', warned.stderr)
        self.assertIn('CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', warned.stdout)

        # Unloading an overridden module on R550 must succeed without SAI_CUDA_DRIVER_CHECK.
        unload_shell = (
            'eval "$(SAI_CUDA_DRIVER_CHECK=warn "$1" sh load cuda/12.6.3)" && '
            'eval "$("$1" sh unload cuda/12.6.3)" && '
            'printf "AFTER=%s\\n" "${CUDA_HOME:-}"'
        )
        unloaded = subprocess.run(
            ['bash', '-c', unload_shell, 'bash', shutil.which('modulecmd')],
            env=dict(os.environ, MODULEPATH=str(self.mod_root), MODULES_PAGER='cat'),
            text=True,
            capture_output=True,
        )
        self.assertEqual(unloaded.returncode, 0, unloaded.stderr)
        self.assertIn('AFTER=\n', unloaded.stdout)

        show = self.run_modulecmd('show', 'cuda/12.6.3')
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertNotIn('CUDA_ERROR_UNSUPPORTED_PTX_VERSION', show.stderr)

        self.sysfs.write_text('590.48.01\n', encoding='utf-8')
        ok_a100 = self.run_modulecmd('load', 'cuda/12.6.3')
        self.assertEqual(ok_a100.returncode, 0, ok_a100.stderr)
        self.assertEqual(ok_a100.stderr, '')
        self.assertIn('CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', ok_a100.stdout)

        self.sysfs.unlink()
        ok_cpu = self.run_modulecmd('load', 'cuda/12.6.3')
        self.assertEqual(ok_cpu.returncode, 0, ok_cpu.stderr)
        self.assertIn('CUDA_HOME=/opt/devtools/nvidia/cuda-12.6.3', ok_cpu.stdout)


class CudaDriverGuardInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='sai-cuda-guard-inst-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cuda_dir = self.root / 'modulefiles/devtools/cuda'
        self.cuda_dir.mkdir(parents=True)
        self.cuda_dir.chmod(0o755)
        self.backup_dir = self.root / 'backups'
        for ver in ('12.4.1', '12.6.3', '12.9.1'):
            path = self.cuda_dir / ver
            path.write_text(sample_cuda_module(ver), encoding='utf-8')
            path.chmod(0o644)
        # Hidden/non-version entries must stay untouched.
        (self.cuda_dir / '.version').write_text('#%Module1.0\nset ModulesVersion "12.4.1"\n', encoding='utf-8')
        (self.cuda_dir / '.version').chmod(0o644)

    def test_check_is_read_only_and_defers_app_runtime_12_9_1(self):
        before = {p.name: p.read_bytes() for p in self.cuda_dir.iterdir()}
        out = io.StringIO()
        with redirect_stdout(out):
            GUARD.run_action('check', module_dir=self.cuda_dir)
        after = {p.name: p.read_bytes() for p in self.cuda_dir.iterdir()}
        self.assertEqual(before, after)
        self.assertIn('deferred: cuda/12.9.1', out.getvalue())
        self.assertIn('cuda/12.6.3', out.getvalue())
        self.assertIn('policy=block', out.getvalue())

    def test_install_verify_repeat_and_byte_exact_remove_leave_no_stray_files(self):
        orig_124 = (self.cuda_dir / '12.4.1').read_bytes()
        orig_126 = (self.cuda_dir / '12.6.3').read_bytes()
        orig_129 = (self.cuda_dir / '12.9.1').read_bytes()

        with redirect_stdout(io.StringIO()):
            GUARD.run_action('install', module_dir=self.cuda_dir, backup_dir=self.backup_dir)
        # Only original entries remain in module_dir (backups stay outside /opt).
        self.assertEqual(sorted(p.name for p in self.cuda_dir.iterdir()), ['.version', '12.4.1', '12.6.3', '12.9.1'])
        self.assertEqual((self.cuda_dir / '12.9.1').read_bytes(), orig_129)
        self.assertIn(GUARD.BEGIN_MARKER, (self.cuda_dir / '12.6.3').read_text(encoding='utf-8'))
        self.assertEqual(len(list(self.backup_dir.glob('*.bak'))), 2)

        # Idempotent repeat install + verify.
        after_first = (self.cuda_dir / '12.6.3').read_bytes()
        with redirect_stdout(io.StringIO()):
            GUARD.run_action('install', module_dir=self.cuda_dir, backup_dir=self.backup_dir)
            self.assertEqual((self.cuda_dir / '12.6.3').read_bytes(), after_first)
            GUARD.run_action('verify', module_dir=self.cuda_dir)

            # Clean rollback restores exact original bytes.
            GUARD.run_action('remove', module_dir=self.cuda_dir, backup_dir=self.root / 'remove-backups')
        self.assertEqual((self.cuda_dir / '12.4.1').read_bytes(), orig_124)
        self.assertEqual((self.cuda_dir / '12.6.3').read_bytes(), orig_126)
        self.assertEqual((self.cuda_dir / '12.9.1').read_bytes(), orig_129)

    def test_headers_and_conditional_body_round_trip_through_external_alias(self):
        real = self.root / 'external' / '12.6.3'
        real.parent.mkdir()
        alias = self.cuda_dir / '12.6'
        alias.symlink_to(real)
        for original in (
            b'#%Module',
            b'#%Module1.0\rif {1} {\r    set x 1\r}',
            b'#%Module1.0\rset x 1\n',
            b'#%Module1.0\nif {1} {\n    set x 1\n}',
            b'#%Module1.0\r\nif {1} {\r\n    set x 1\r\n}',
        ):
            with self.subTest(original=original), redirect_stdout(io.StringIO()):
                real.write_bytes(original)
                real.chmod(0o664)
                before = real.stat()
                for mode in ('install', 'install', 'remove'):
                    GUARD.run_action(mode, module_dir=self.cuda_dir, versions=['12.6'],
                                     backup_dir=self.backup_dir)
                    self.assertTrue(alias.is_symlink())
                    after = real.stat()
                    self.assertEqual((after.st_uid, after.st_gid, after.st_mode),
                                     (before.st_uid, before.st_gid, before.st_mode))
                self.assertEqual(real.read_bytes(), original)

    def test_remove_previously_guarded_cr_header_with_body(self):
        # Earlier installers marked a lone CR as missing a newline and appended LF.
        guarded = '#%Module1.0\r\n' + GUARD.BEGIN_MARKER + '\n' + GUARD.ADDED_NEWLINE
        guarded += GUARD.END_MARKER + '\nset x 1\n'
        self.assertEqual(GUARD.remove_guard(guarded), '#%Module1.0\rset x 1\n')

    @unittest.skipUnless(shutil.which('tclsh'), 'Tcl interpreter is required')
    def test_continued_header_keeps_comment_and_branch_in_original_scope(self):
        text = '#%Module1.0 \\\ncontinued comment\nif {1} {\n    puts OK\n}\n'
        block = GUARD.render_guard_block('12.6.3', compat_dir='/opt/CUDA {archive')
        updated = GUARD.apply_guard(text, block)
        script = 'proc module-info args {return 0}\n' + updated
        result = subprocess.run(['tclsh'], input=script, capture_output=True, text=True, check=True)
        self.assertEqual(result.stderr, '')
        self.assertEqual(result.stdout, 'OK\n')
        self.assertEqual(GUARD.remove_guard(updated), text)

    def test_remove_custom_release_without_repeating_the_install_policy(self):
        path = self.cuda_dir / '12.6.99'
        original = sample_cuda_module('12.6.99')
        path.write_text(original)
        path.chmod(0o644)
        args = dict(module_dir=self.cuda_dir, versions=[path.name], backup_dir=self.backup_dir)
        with redirect_stdout(io.StringIO()):
            GUARD.run_action('install', min_driver='560.35.05', **args)
            GUARD.run_action('remove', **args)
        self.assertEqual(path.read_text(), original)

    def test_install_refuses_to_replace_another_owners_file(self):
        target = self.cuda_dir / '12.6.3'
        original = target.read_bytes()
        with mock.patch.object(GUARD.os, 'geteuid', return_value=target.stat().st_uid + 1):
            with self.assertRaises(PermissionError):
                GUARD.run_action('install', module_dir=self.cuda_dir, versions=['12.6.3'],
                                 backup_dir=self.backup_dir)
        self.assertEqual(target.read_bytes(), original)

    def test_coexists_with_sparse_direct_solvers_managed_cudss_block(self):
        solvers = load_module('sparse_solvers_check', SPARSE_SOLVER_PATH)
        p129 = self.cuda_dir / '12.9.1'
        p129.write_text(solvers.module_update('cudss', p129.read_text(encoding='utf-8')), encoding='utf-8')
        with_cudss = p129.read_text(encoding='utf-8')
        self.assertIn('# BEGIN SAI SOLVER cudss', with_cudss)

        with redirect_stdout(io.StringIO()):
            GUARD.run_action('install', module_dir=self.cuda_dir, versions=['12.9.1'], backup_dir=self.backup_dir)
        guarded = p129.read_text(encoding='utf-8')
        self.assertIn(GUARD.BEGIN_MARKER, guarded)
        self.assertIn('policy=warn', guarded)
        self.assertIn('# BEGIN SAI SOLVER cudss', guarded)
        # Re-running sparse-direct-solvers module_update remains idempotent with guard installed.
        self.assertEqual(solvers.module_update('cudss', guarded), guarded)

        with redirect_stdout(io.StringIO()):
            GUARD.run_action('remove', module_dir=self.cuda_dir, versions=['12.9.1'],
                             backup_dir=self.root / 'remove-backups')
        self.assertEqual(p129.read_text(encoding='utf-8'), with_cudss)

    def test_preserves_symlinks_and_rejects_unsafe_permissions_and_malformed_blocks(self):
        real_dir = self.root / 'real-modules'
        real_dir.mkdir()
        real_126 = real_dir / 'cuda-12.6.3'
        real_126.write_text(sample_cuda_module('12.6.3'), encoding='utf-8')
        real_126.chmod(0o664)
        link = self.cuda_dir / '12.6.3'
        link.unlink()
        link.symlink_to(real_126)

        with redirect_stdout(io.StringIO()):
            GUARD.run_action('install', module_dir=self.cuda_dir, versions=['12.6.3'], backup_dir=self.backup_dir)
        self.assertTrue(link.is_symlink())
        self.assertIn(GUARD.BEGIN_MARKER, real_126.read_text(encoding='utf-8'))
        self.assertEqual(real_126.stat().st_mode & 0o777, 0o664)

        # Reject world-writable and non-world-readable modulefiles.
        for bad_mode in (0o666, 0o600):
            real_126.chmod(bad_mode)
            with self.subTest(bad_mode=oct(bad_mode)), self.assertRaisesRegex(ValueError, 'Unsafe shared modulefile'):
                GUARD.run_action('check', module_dir=self.cuda_dir, versions=['12.6.3'])
        real_126.chmod(0o644)

        # Reject malformed/unmatched guard markers without overwriting.
        real_126.write_text('#%Module1.0\n# BEGIN SAI CUDA DRIVER GUARD\nsetenv BROKEN 1\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Malformed managed CUDA driver guard'):
            GUARD.run_action('check', module_dir=self.cuda_dir, versions=['12.6.3'])

        # Reject non-Tcl modulefile and unknown future CUDA version without --min-driver.
        unknown = self.cuda_dir / '12.99.0'
        unknown.write_text(sample_cuda_module('12.99.0'), encoding='utf-8')
        unknown.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'no built-in NVIDIA minimum driver'):
            GUARD.run_action('check', module_dir=self.cuda_dir, versions=['12.99.0'])
        with redirect_stdout(io.StringIO()):
            GUARD.run_action('check', module_dir=self.cuda_dir, versions=['12.99.0'], min_driver='590.48.01')

        non_tcl = self.cuda_dir / '12.8.1'
        non_tcl.write_text('setenv("CUDA_HOME", "/opt/cuda")\n', encoding='utf-8')
        non_tcl.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'Tcl #%Module'):
            GUARD.run_action('check', module_dir=self.cuda_dir, versions=['12.8.1'])

        # Reject duplicate version symlinks targeting the same physical file.
        real_126.write_text(sample_cuda_module('12.6.3'), encoding='utf-8')
        alias = self.cuda_dir / '12.6'
        alias.symlink_to(real_126)
        with self.assertRaisesRegex(ValueError, 'Multiple CUDA versions point to the same modulefile'):
            GUARD.run_action('check', module_dir=self.cuda_dir, versions=['12.6', '12.6.3'])

    def test_symlink_aliases_preserve_12_9_1_protection_and_deduplicate_targets(self):
        orig_129 = (self.cuda_dir / '12.9.1').read_bytes()
        (self.cuda_dir / '12.9').symlink_to('12.9.1')
        (self.cuda_dir / '12.6').symlink_to('12.6.3')

        out = io.StringIO()
        with redirect_stdout(out):
            GUARD.run_action('install', module_dir=self.cuda_dir, backup_dir=self.backup_dir)
        # Protected 12.9.1 MUST stay completely untouched despite the 12.9 -> 12.9.1 symlink.
        self.assertEqual((self.cuda_dir / '12.9.1').read_bytes(), orig_129)
        self.assertTrue((self.cuda_dir / '12.9').is_symlink())
        self.assertIn('deferred: cuda/12.9.1', out.getvalue())
        self.assertIn('aliases: 12.9', out.getvalue())

        # Non-protected alias 12.6 -> 12.6.3 deduplicates to canonical 12.6.3 (560.35.05) and keeps symlink.
        self.assertTrue((self.cuda_dir / '12.6').is_symlink())
        text_1263 = (self.cuda_dir / '12.6.3').read_text(encoding='utf-8')
        self.assertIn('min_driver=560.35.05', text_1263)
        self.assertIn('cuda/12.6.3', text_1263)

        # Explicit alias targeting protected 12.9.1 or mismatched versioned file must be refused.
        with self.assertRaisesRegex(ValueError, 'protected CUDA modulefile'):
            GUARD.run_action('install', module_dir=self.cuda_dir, versions=['12.9'], backup_dir=self.backup_dir)
        self.assertEqual((self.cuda_dir / '12.9.1').read_bytes(), orig_129)

        with self.assertRaisesRegex(ValueError, 'symlink target cuda/12.6.3'):
            GUARD.run_action('check', module_dir=self.cuda_dir, versions=['12.6'])

        # Auto-discovery with --include-app-runtime guards 12.9.1 once with warn policy and 575.57.08.
        with redirect_stdout(io.StringIO()):
            GUARD.run_action(
                'install',
                module_dir=self.cuda_dir,
                include_app_runtime=True,
                backup_dir=self.root / 'backups-all',
            )
        text_1291 = (self.cuda_dir / '12.9.1').read_text(encoding='utf-8')
        self.assertIn('cuda/12.9.1, min_driver=575.57.08, policy=warn', text_1291)
        self.assertTrue((self.cuda_dir / '12.9').is_symlink())

    def test_cross_directory_public_alias_only_auto_and_explicit_install_enforce_real_target_threshold(self):
        # Module tree exposes ONLY public alias cuda/12.2 pointing to /external/12.2.1 (plus 11.8).
        ext_dir = self.root / 'external-cuda-modules'
        ext_dir.mkdir(mode=0o755)
        real_1221 = ext_dir / '12.2.1'
        orig_1221 = sample_cuda_module('12.2.1')
        real_1221.write_text(orig_1221, encoding='utf-8')
        real_1221.chmod(0o644)

        alias_mod_root = self.root / 'alias-only-tree'
        alias_cuda_dir = alias_mod_root / 'cuda'
        alias_cuda_dir.mkdir(parents=True)
        alias_cuda_dir.chmod(0o755)
        (alias_cuda_dir / '11.8').write_text(sample_cuda_module('11.8'), encoding='utf-8')
        (alias_cuda_dir / '11.8').chmod(0o644)
        public_alias = alias_cuda_dir / '12.2'
        public_alias.symlink_to(real_1221)
        self.assertFalse((alias_cuda_dir / '12.2.1').exists())

        sysfs = self.root / 'alias-sysfs-version'
        procfs = self.root / 'alias-procfs-version'
        driver_files = (str(sysfs), str(procfs))

        def check_runtime_threshold():
            self.assertTrue(public_alias.is_symlink())
            guarded = real_1221.read_text(encoding='utf-8')
            self.assertIn('cuda/12.2.1, min_driver=535.86.09, policy=block', guarded)
            self.assertNotIn('535.54.03', guarded.splitlines()[2])
            if shutil.which('tclsh'):
                script_path = self.root / 'eval_cross_alias.tcl'
                # Driver 535.80 (>= 12.2 GA 535.54.03, < 12.2.1 535.86.09) MUST block cuda/12.2.
                sysfs.write_text('535.80\n', encoding='utf-8')
                script_path.write_text(
                    tcl_harness(public_alias, mode='load', modname='cuda/12.2', sysfs_target=sysfs),
                    encoding='utf-8',
                )
                blocked = subprocess.run([shutil.which('tclsh'), str(script_path)], text=True, capture_output=True)
                self.assertNotEqual(blocked.returncode, 0)
                self.assertIn('requires NVIDIA driver >= 535.86.09', blocked.stderr)
                self.assertIn('Compatible module on this node: module load cuda/11.8', blocked.stderr)
                self.assertNotIn('module load cuda/12.2', blocked.stderr)
                # Driver 535.86.09 satisfies 12.2.1 and loads silently.
                sysfs.write_text('535.86.09\n', encoding='utf-8')
                ok = subprocess.run([shutil.which('tclsh'), str(script_path)], text=True, capture_output=True)
                self.assertEqual(ok.returncode, 0, ok.stderr)
                self.assertIn('SETENV CUDA_HOME=/opt/devtools/nvidia/cuda-12.2.1', ok.stdout)
            if shutil.which('modulecmd'):
                env = dict(os.environ, MODULEPATH=str(alias_mod_root), MODULES_PAGER='cat')
                for k in ('LOADEDMODULES', '_LMFILES_', 'SAI_CUDA_DRIVER_CHECK', 'CUDA_HOME'):
                    env.pop(k, None)
                shell = 'out=$("$1" sh load cuda/12.2); eval "$out"; rc=$?; printf "CUDA_HOME=%s\\n" "${CUDA_HOME:-}"; exit "$rc"'
                sysfs.write_text('535.80\n', encoding='utf-8')
                m_blocked = subprocess.run(
                    ['bash', '-c', shell, 'bash', shutil.which('modulecmd')],
                    env=env, text=True, capture_output=True,
                )
                self.assertNotEqual(m_blocked.returncode, 0)
                self.assertIn('535.86.09', m_blocked.stderr)
                self.assertIn('CUDA_HOME=\n', m_blocked.stdout)
                sysfs.write_text('535.86.09\n', encoding='utf-8')
                m_ok = subprocess.run(
                    ['bash', '-c', shell, 'bash', shutil.which('modulecmd')],
                    env=env, text=True, capture_output=True,
                )
                self.assertEqual(m_ok.returncode, 0, m_ok.stderr)
                self.assertIn('CUDA_HOME=/opt/devtools/nvidia/cuda-12.2.1', m_ok.stdout)

        # Case 1: Default auto-discovery install + post-install self-verify + remove.
        with redirect_stdout(io.StringIO()):
            GUARD.run_action(
                'install',
                module_dir=alias_cuda_dir,
                backup_dir=self.root / 'alias-auto-bak',
                driver_version_files=driver_files,
            )
            GUARD.run_action('verify', module_dir=alias_cuda_dir, driver_version_files=driver_files)
        check_runtime_threshold()
        with redirect_stdout(io.StringIO()):
            GUARD.run_action(
                'remove',
                module_dir=alias_cuda_dir,
                backup_dir=self.root / 'alias-auto-rem-bak',
                driver_version_files=driver_files,
            )
        self.assertEqual(real_1221.read_text(encoding='utf-8'), orig_1221)

        # Case 2: Explicit --version 12.2 install + post-install self-verify + remove.
        with redirect_stdout(io.StringIO()):
            GUARD.run_action(
                'install',
                module_dir=alias_cuda_dir,
                versions=['12.2'],
                backup_dir=self.root / 'alias-explicit-bak',
                driver_version_files=driver_files,
            )
            GUARD.run_action(
                'verify',
                module_dir=alias_cuda_dir,
                versions=['12.2'],
                driver_version_files=driver_files,
            )
        check_runtime_threshold()
        with redirect_stdout(io.StringIO()):
            GUARD.run_action(
                'remove',
                module_dir=alias_cuda_dir,
                versions=['12.2'],
                backup_dir=self.root / 'alias-explicit-rem-bak',
                driver_version_files=driver_files,
            )
        self.assertEqual(real_1221.read_text(encoding='utf-8'), orig_1221)
        self.assertTrue(public_alias.is_symlink())

    def test_backup_dir_inside_module_dir_is_rejected_without_creating_files(self):
        nested = self.cuda_dir / 'backups-nested'
        with self.assertRaisesRegex(ValueError, 'Refusing backup directory inside module directory'):
            GUARD.run_action('install', module_dir=self.cuda_dir, versions=['12.6.3'], backup_dir=nested)
        self.assertFalse(nested.exists())
        with self.assertRaisesRegex(ValueError, 'Refusing backup directory inside module directory'):
            GUARD.run_action('install', module_dir=self.cuda_dir, versions=['12.6.3'], backup_dir=self.cuda_dir)

    def test_non_root_preserves_group_ownership_on_install_and_remove(self):
        target = self.cuda_dir / '12.6.3'
        orig_bytes = target.read_bytes()
        target.chmod(0o664)

        # Real supplementary-group test when the runner belongs to more than one group.
        extra_gids = [gid for gid in os.getgroups() if gid != os.getegid()]
        if os.geteuid() != 0 and extra_gids:
            alt_gid = extra_gids[0]
            os.chown(target, -1, alt_gid)
            self.assertEqual(target.stat().st_gid, alt_gid)
            with redirect_stdout(io.StringIO()):
                GUARD.run_action('install', module_dir=self.cuda_dir, versions=['12.6.3'], backup_dir=self.backup_dir)
            self.assertEqual(target.stat().st_gid, alt_gid)
            self.assertEqual(target.stat().st_mode & 0o777, 0o664)
            with redirect_stdout(io.StringIO()):
                GUARD.run_action(
                    'remove',
                    module_dir=self.cuda_dir,
                    versions=['12.6.3'],
                    backup_dir=self.root / 'remove-gid-backups',
                )
            self.assertEqual(target.stat().st_gid, alt_gid)
            self.assertEqual(target.stat().st_mode & 0o777, 0o664)
            self.assertEqual(target.read_bytes(), orig_bytes)

        # Deterministic non-root fchown contract test (runs even on single-group hosts).
        fake_gid = os.getegid() + 777
        real_stat = target.stat()
        fake_stat = mock.MagicMock(wraps=real_stat)
        fake_stat.st_uid = real_stat.st_uid
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = (real_stat.st_mode & ~0o777) | 0o664
        fchown_calls = []

        def record_fchown(fd, uid, gid):
            fchown_calls.append((uid, gid))

        with (
            mock.patch.object(GUARD.os, 'geteuid', return_value=1000),
            mock.patch.object(GUARD.os, 'fchown', side_effect=record_fchown),
        ):
            GUARD.atomic_write_preserving_meta(target, orig_bytes.decode('utf-8'), fake_stat)
        self.assertEqual(fchown_calls, [(-1, fake_gid)])
        self.assertEqual(target.stat().st_mode & 0o777, 0o664)

        # If non-root cannot preserve st_gid, fail closed before replacing the file.
        before_ino = target.stat().st_ino
        with (
            mock.patch.object(GUARD.os, 'geteuid', return_value=1000),
            mock.patch.object(GUARD.os, 'fchown', side_effect=PermissionError('Operation not permitted')),
            self.assertRaisesRegex(PermissionError, 'Cannot preserve group ownership'),
        ):
            GUARD.atomic_write_preserving_meta(target, '#%Module1.0\nsetenv BROKEN 1\n', fake_stat)
        self.assertEqual(target.stat().st_ino, before_ino)
        self.assertEqual(target.read_bytes(), orig_bytes)

    def test_wrapper_script_runs_cli_check_install_verify(self):
        wrapper = ROOT / 'deployment/cuda-driver-guard/install.sh'
        # Verify before install must fail non-zero.
        pre_verify = subprocess.run(
            ['bash', str(wrapper), '--verify', '--module-dir', str(self.cuda_dir), '--version', '12.6.3'],
            text=True,
            capture_output=True,
        )
        self.assertEqual(pre_verify.returncode, 1)
        self.assertIn('differs or missing', pre_verify.stderr)
        for flag in ('--check', '--install', '--verify'):
            args = ['bash', str(wrapper), flag, '--module-dir', str(self.cuda_dir), '--version', '12.6.3']
            if flag == '--install':
                args += ['--backup-dir', str(self.backup_dir)]
            result = subprocess.run(args, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
