"""Offline tests for the copyright-safe commercial VASP known-issues and capability auditor."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
AUDIT_PY = ROOT / 'deployment/vasp-maintenance/audit.py'
AUDIT_SH = ROOT / 'deployment/vasp-maintenance/audit.sh'
CATALOG_JSON = ROOT / 'deployment/vasp-maintenance/known_issues_catalog.json'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AUDIT = load_module('vasp_maintenance_audit', AUDIT_PY)


def write_fake_elf(path, markers):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = b'\x7fELF\x02\x01\x01\x00' + (b'\x00' * 32) + b'\x00'.join(markers) + b'\x00'
    path.write_bytes(payload)
    path.chmod(0o755)
    return path


class VaspCatalogTests(unittest.TestCase):
    def setUp(self):
        self.catalog = AUDIT.load_catalog(CATALOG_JSON)

    def test_catalog_schema_uniqueness_and_public_metadata_only(self):
        issues = self.catalog['known_issues']
        self.assertGreaterEqual(len(issues), 90)
        ids = [it['id'] for it in issues]
        self.assertEqual(len(ids), len(set(ids)), 'duplicate known issue IDs')
        valid_severities = {'critical', 'high', 'medium', 'low'}
        valid_classes = {
            'official_patch_or_documented_fix',
            'build_config_workaround',
            'upgrade_recommended_not_backportable',
            'open_upstream_workaround',
            'open_upstream_no_workaround',
            'platform_not_applicable',
        }
        for it in issues:
            self.assertIn(it['severity'], valid_severities)
            self.assertIn(it['backport_class'], valid_classes)
            self.assertTrue(
                it['reference_url'].startswith('https://vasp.at/wiki/index.php/Known_issues#KnownIssue')
            )
            # Catalog must never embed proprietary Fortran source blocks.
            upper = it['summary'].upper()
            self.assertNotIn('END SUBROUTINE', upper)
            self.assertNotIn('IMPLICIT NONE', upper)
            self.assertNotIn('ENDDO', upper)

    def test_version_matching_accuracy_for_key_official_issues(self):
        # KnownIssue #66: KPAR>1 SCF hang (since 6.1.0, partially 6.6.0) affects 6.4.2..6.6.0.
        m642 = {it['id'] for it in AUDIT.matching_issues_for_version('6.4.2', self.catalog)}
        m643 = {it['id'] for it in AUDIT.matching_issues_for_version('6.4.3', self.catalog)}
        m651 = {it['id'] for it in AUDIT.matching_issues_for_version('6.5.1', self.catalog)}
        m660 = {it['id'] for it in AUDIT.matching_issues_for_version('6.6.0', self.catalog)}
        m661 = {it['id'] for it in AUDIT.matching_issues_for_version('6.6.1', self.catalog)}

        for s in (m642, m643, m651, m660):
            self.assertIn(66, s)

        # KnownIssue #94: spin-polarized meta-GGA forces introduced in 6.6.0, fixed in 6.6.1.
        self.assertNotIn(94, m651)
        self.assertIn(94, m660)
        self.assertNotIn(94, m661)

        # KnownIssue #34: LATTICE_CONSTRAINTS with ISIF=4,5 (since 6.4.3, fixed 6.5.1).
        self.assertNotIn(34, m642)
        self.assertIn(34, m643)
        self.assertNotIn(34, m651)

        # KnownIssue #125 (noncollinear ELPH PAW Hermitian): since 6.5.0, fixed 6.6.0.
        self.assertNotIn(125, m643)
        self.assertIn(125, m651)
        self.assertNotIn(125, m660)

        # KnownIssue #126 (vasp_ncl ELPH long-range): since 6.5.0, open.
        self.assertIn(126, m651)
        self.assertIn(126, m660)
        self.assertIn(126, m661)

        # Platform-specific AMD/Intel GPU issues (#115, #120) excluded from applicable default list,
        # but included when include_non_applicable_platforms=True.
        self.assertNotIn(115, m660)
        all_660 = {
            it['id']
            for it in AUDIT.matching_issues_for_version(
                '6.6.0', self.catalog, include_non_applicable_platforms=True
            )
        }
        self.assertIn(115, all_660)
        self.assertNotIn(120, all_660)

    def test_vtst_and_cell_constraint_metadata_present(self):
        for ver in ('6.4.2', '6.4.3', '6.5.1', '6.6.0', '6.6.1'):
            entry = self.catalog['vtst_releases'][ver]
            self.assertEqual(entry['upstream_license'], 'Apache-2.0')
            self.assertIn('henkelmangroup/vtstcode', entry['upstream_repo'])
        self.assertEqual(self.catalog['cell_constraints']['native_lattice_constraints']['introduced_in'], '6.4.3')


class VaspInstallationAuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='sai-vasp-audit-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.app_root = self.root / 'opt/apps/vasp'
        self.mod_dir = self.root / 'opt/modules/modulefiles/apps/vasp'
        self.build_root = self.app_root / 'build'
        self.app_root.mkdir(parents=True)
        self.mod_dir.mkdir(parents=True)
        self.build_root.mkdir(parents=True)

        # Populate synthetic 6.4.2 (with VTST, OPTCELL, KPAR fix receipt) and 6.6.0 (vanilla only).
        d642_avx2 = self.app_root / '6.4.2_nvhpc_avx2'
        d642_avx512 = self.app_root / '6.4.2_nvhpc_avx512'
        d660_avx2 = self.app_root / '6.6.0_nvhpc_avx2'

        write_fake_elf(
            d642_avx2 / 'vasp_std',
            [b'__pgi_uacc_cuda_wait', b'libnccl.so', b'libhdf5_fortran', b'LWANNIER90'],
        )
        write_fake_elf(
            d642_avx2 / 'vasp_std_vtst',
            [b'VTST: version 4.2, (04/01/24)', b'chain_stress_', b'neb_init_', b'__pgi_uacc_'],
        )
        write_fake_elf(
            d642_avx2 / 'vasp_std_constr',
            [b'OPTCELL', b'__pgi_uacc_'],
        )
        (d642_avx2 / 'SCF_KPAR_FIX.json').write_text(
            json.dumps({'known_issue': 66, 'status': 'applied', 'scope': 'vasp_std'}),
            encoding='utf-8',
        )
        write_fake_elf(d642_avx512 / 'vasp_std', [b'__pgi_uacc_'])
        write_fake_elf(
            d660_avx2 / 'vasp_std',
            [b'LATTICE_CONSTRAINTS', b'ICONST', b'__pgi_uacc_', b'vaspout.h5'],
        )

        # Build trees: 6.4.2 has vanilla+vtst+constr, 6.6.0 has vanilla only.
        for tree in ('vasp.6.4.2', 'vasp.6.4.2_vtst', 'vasp.6.4.2_constr', 'vasp.6.6.0'):
            (self.build_root / tree).mkdir()

        # Modulefiles matching site SIMD auto-detect layout (6.6.0 intentionally missing avx512 dir).
        (self.mod_dir / '6.4.2-nvhpc').write_text(
            '#%Module1.0\n'
            'set vasp_ver "6.4.2"\n'
            'module-whatis "VASP ${vasp_ver} GPU OpenACC"\n'
            'module load fftw/3.3.10 openmpi/5.0\n'
            'prepend-path PATH /opt/apps/vasp/${vasp_ver}_nvhpc_${avx_flag}\n',
            encoding='utf-8',
        )
        (self.mod_dir / '6.6.0-nvhpc').write_text(
            '#%Module1.0\n'
            'set vasp_ver "6.6.0"\n'
            'module-whatis "VASP ${vasp_ver} GPU OpenACC"\n'
            'module load fftw/3.3.10 openmpi/5.0\n'
            'prepend-path PATH /opt/apps/vasp/${vasp_ver}_nvhpc_${avx_flag}\n',
            encoding='utf-8',
        )

    def test_read_only_audit_detects_capabilities_missing_variants_and_known_issues(self):
        report = AUDIT.audit_installation(
            app_root=self.app_root,
            module_dir=self.mod_dir,
            build_root=self.build_root,
            catalog_path=CATALOG_JSON,
        )
        self.assertTrue(report['read_only'])
        self.assertEqual(report['discovered_versions'], ['6.4.2', '6.6.0'])

        r642 = report['version_reports']['6.4.2']
        self.assertEqual(report['inspection_mode'], 'static_binary_markers_only')
        self.assertFalse(report['runtime_validated'])
        self.assertTrue(r642['vtst_marker_present'])
        self.assertTrue(r642['optcell_marker_present'])
        self.assertFalse(r642['native_lattice_constraints_marker_present'])
        self.assertFalse(r642['runtime_validated'])
        self.assertEqual(r642['executable_binary_count'], 4)
        self.assertEqual(r642['kpar_fix_receipt_status'], 'verified')
        self.assertEqual(r642['kpar_fix_receipt_dirs'], ['6.4.2_nvhpc_avx2'])
        self.assertEqual(r642['unverified_kpar_fix_receipt_dirs'], [])
        self.assertEqual(r642['build_tree_variants'], ['constr', 'vanilla', 'vtst'])
        self.assertIn(66, r642['critical_issue_ids'])

        r660 = report['version_reports']['6.6.0']
        self.assertFalse(r660['vtst_marker_present'])
        self.assertFalse(r660['optcell_marker_present'])
        self.assertTrue(r660['native_lattice_constraints_marker_present'])
        self.assertFalse(r660['runtime_validated'])
        self.assertEqual(r660['kpar_fix_receipt_status'], 'absent')
        self.assertEqual(r660['build_tree_variants'], ['vanilla'])
        self.assertIn(94, r660['critical_issue_ids'])

        # Modulefile expansion detects missing 6.6.0_nvhpc_avx512 target directory
        # and does not export free-form whatis descriptions.
        mods = {m['module']: m for m in report['modules']}
        self.assertNotIn('whatis', mods['vasp/6.4.2-nvhpc'])
        self.assertEqual(mods['vasp/6.4.2-nvhpc']['missing_target_dirs'], [])
        self.assertEqual(
            mods['vasp/6.6.0-nvhpc']['missing_target_dirs'],
            [str(self.app_root / '6.6.0_nvhpc_avx512')],
        )

        # Verify parsed numeric VTST version extraction and static marker naming.
        dir_map = {d['name']: d for d in report['install_dirs']}
        bins_642 = {b['name']: b for b in dir_map['6.4.2_nvhpc_avx2']['binaries']}
        self.assertEqual(bins_642['vasp_std_vtst']['vtst_version'], '4.2')
        self.assertTrue(bins_642['vasp_std_vtst']['is_executable_elf'])
        self.assertTrue(bins_642['vasp_std_vtst']['vtst_marker'])
        self.assertFalse(bins_642['vasp_std_vtst']['runtime_validated'])
        self.assertTrue(bins_642['vasp_std']['hdf5_marker'])
        self.assertTrue(bins_642['vasp_std']['wannier90_marker'])
        self.assertFalse(bins_642['vasp_std']['vtst_marker'])

    def test_json_and_markdown_filter_shareable_fields_and_strip_private_notes(self):
        # Plant synthetic private notes across receipt, module whatis, module load comment,
        # and VTST banner tail; none may appear in JSON or Markdown output.
        d642 = self.app_root / '6.4.2_nvhpc_avx2'
        write_fake_elf(
            d642 / 'vasp_std_vtst',
            [
                b'VTST: version 4.2.1, (04/01/24) PRIVATE_VTST_TAIL_NOTE_993',
                b'chain_stress_',
                b'neb_init_',
            ],
        )
        (d642 / 'SCF_KPAR_FIX.json').write_text(
            json.dumps({
                'known_issue': 66,
                'applied': True,
                'scope': ['vasp_std', 'vasp_std_vtst'],
                'applied_date': '2026-12-12',
                'patch_refs': ['MR!1520', 'MR!1574'],
                'notes': 'PRIVATE_RECEIPT_NOTE_991',
                'operator': 'PRIVATE_OPERATOR_995',
            }),
            encoding='utf-8',
        )
        (self.mod_dir / '6.4.2-nvhpc').write_text(
            '#%Module1.0\n'
            'set vasp_ver "6.4.2"\n'
            'module-whatis "VASP ${vasp_ver} PRIVATE_WHATIS_NOTE_992"\n'
            'module load fftw/3.3.10 openmpi/5.0 # PRIVATE_LOAD_COMMENT_994\n'
            'prepend-path PATH /opt/apps/vasp/${vasp_ver}_nvhpc_${avx_flag}\n',
            encoding='utf-8',
        )

        report = AUDIT.audit_installation(
            app_root=self.app_root,
            module_dir=self.mod_dir,
            build_root=self.build_root,
            catalog_path=CATALOG_JSON,
        )
        json_text = json.dumps(report, indent=2, ensure_ascii=False)
        md_text = AUDIT.format_markdown(report)
        for secret in (
            'PRIVATE_RECEIPT_NOTE_991',
            'PRIVATE_WHATIS_NOTE_992',
            'PRIVATE_VTST_TAIL_NOTE_993',
            'PRIVATE_LOAD_COMMENT_994',
            'PRIVATE_OPERATOR_995',
        ):
            self.assertNotIn(secret, json_text)
            self.assertNotIn(secret, md_text)

        dir_642 = {d['name']: d for d in report['install_dirs']}['6.4.2_nvhpc_avx2']
        self.assertEqual(dir_642['kpar_fix_receipt_status'], 'verified')
        self.assertEqual(
            dir_642['kpar_fix_receipt'],
            {
                'known_issue': 66,
                'status': 'applied',
                'scope': ['vasp_std', 'vasp_std_vtst'],
                'applied_date': '2026-12-12',
                'patch_refs': ['MR!1520', 'MR!1574'],
            },
        )
        bins_642 = {b['name']: b for b in dir_642['binaries']}
        self.assertEqual(bins_642['vasp_std_vtst']['vtst_version'], '4.2.1')
        mods = {m['module']: m for m in report['modules']}
        self.assertEqual(mods['vasp/6.4.2-nvhpc']['dependencies'], ['fftw/3.3.10', 'openmpi/5.0'])
        self.assertNotIn('whatis', mods['vasp/6.4.2-nvhpc'])

    def test_malformed_or_invalid_kpar_receipt_marked_unverified_never_yes(self):
        cases = (
            ('6.5.1_corrupt_json', '{malformed json PRIVATE_BAD_JSON_996'),
            ('6.5.1_wrong_issue', json.dumps({'known_issue': 99, 'scope': 'vasp_std'})),
            ('6.5.1_bool_issue', json.dumps({'known_issue': True})),
            ('6.5.1_freeform_scope', json.dumps({'known_issue': 66, 'scope': 'vasp_std PRIVATE_SCOPE_997'})),
        )
        for dirname, content in cases:
            d = self.app_root / dirname
            write_fake_elf(d / 'vasp_std', [b'__pgi_uacc_'])
            (d / 'SCF_KPAR_FIX.json').write_text(content, encoding='utf-8')

        report = AUDIT.audit_installation(
            app_root=self.app_root,
            module_dir=self.mod_dir,
            build_root=self.build_root,
            catalog_path=CATALOG_JSON,
        )
        json_text = json.dumps(report, indent=2, ensure_ascii=False)
        md_text = AUDIT.format_markdown(report)
        self.assertNotIn('PRIVATE_BAD_JSON_996', json_text)
        self.assertNotIn('PRIVATE_SCOPE_997', json_text)

        r651 = report['version_reports']['6.5.1']
        self.assertEqual(r651['kpar_fix_receipt_status'], 'unverified')
        self.assertEqual(r651['kpar_fix_receipt_dirs'], [])
        self.assertEqual(
            sorted(r651['unverified_kpar_fix_receipt_dirs']),
            sorted(name for name, _ in cases),
        )

        dir_map = {d['name']: d for d in report['install_dirs']}
        for dirname, _ in cases:
            self.assertEqual(dir_map[dirname]['kpar_fix_receipt_status'], 'unverified')
            self.assertIsNone(dir_map[dirname]['kpar_fix_receipt'])
            row = next(line for line in md_text.splitlines() if f'| `{dirname}` |' in line)
            self.assertTrue(row.endswith('| unverified |'), row)
            self.assertNotIn('| yes |', row)

    def test_same_line_tcl_module_load_and_whatis_excludes_subsequent_command_words(self):
        (self.mod_dir / '6.4.2-nvhpc').write_text(
            '#%Module1.0\n'
            'set vasp_ver "6.4.2"\n'
            'module load fftw/3.3.10 openmpi/5.0; module-whatis "VASP 6.4.2 PRIVATE_SAMELINE_DESC_998"\n'
            'module load "ambiguous/dep; module-whatis PRIVATE_QUOTED_999"\n'
            'prepend-path PATH /opt/apps/vasp/${vasp_ver}_nvhpc_${avx_flag}; module-whatis "PRIVATE_PREPEND_1000"\n',
            encoding='utf-8',
        )
        res_json = subprocess.run(
            [
                'bash', str(AUDIT_SH),
                '--app-root', str(self.app_root),
                '--module-dir', str(self.mod_dir),
                '--format', 'json',
            ],
            text=True,
            capture_output=True,
        )
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        res_md = subprocess.run(
            [
                'bash', str(AUDIT_SH),
                '--app-root', str(self.app_root),
                '--module-dir', str(self.mod_dir),
                '--format', 'markdown',
            ],
            text=True,
            capture_output=True,
        )
        self.assertEqual(res_md.returncode, 0, res_md.stderr)

        for secret in (
            'PRIVATE_SAMELINE_DESC_998',
            'PRIVATE_QUOTED_999',
            'PRIVATE_PREPEND_1000',
            'module-whatis',
        ):
            self.assertNotIn(secret, res_json.stdout)
            self.assertNotIn(secret, res_md.stdout)

        report = json.loads(res_json.stdout)
        mods = {m['module']: m for m in report['modules']}
        self.assertEqual(mods['vasp/6.4.2-nvhpc']['dependencies'], ['fftw/3.3.10', 'openmpi/5.0'])
        self.assertEqual(mods['vasp/6.4.2-nvhpc']['missing_target_dirs'], [])

    def test_failed_or_unsubstantiated_kpar_receipt_stays_unverified(self):
        cases = (
            ('6.5.1_failed_status', {'known_issue': 66, 'status': 'failed', 'scope': 'vasp_std'}),
            ('6.5.1_applied_false', {'known_issue': 66, 'applied': False, 'scope': 'vasp_std'}),
            ('6.5.1_explicit_error', {'known_issue': 66, 'outcome': 'error', 'error': 'PRIVATE_ERR_DETAIL_1001'}),
            ('6.5.1_contradictory', {'known_issue': 66, 'status': 'applied', 'applied': False}),
            ('6.5.1_status_with_error', {'known_issue': 66, 'status': 'applied', 'error': 'hunk failed'}),
            ('6.5.1_no_success_proof', {'known_issue': 66, 'scope': 'vasp_std'}),
        )
        for dirname, payload in cases:
            d = self.app_root / dirname
            write_fake_elf(d / 'vasp_std', [b'__pgi_uacc_'])
            (d / 'SCF_KPAR_FIX.json').write_text(json.dumps(payload), encoding='utf-8')

        report = AUDIT.audit_installation(
            app_root=self.app_root,
            module_dir=self.mod_dir,
            build_root=self.build_root,
            catalog_path=CATALOG_JSON,
        )
        json_text = json.dumps(report, indent=2, ensure_ascii=False)
        md_text = AUDIT.format_markdown(report)
        self.assertNotIn('PRIVATE_ERR_DETAIL_1001', json_text)
        self.assertNotIn('PRIVATE_ERR_DETAIL_1001', md_text)

        r651 = report['version_reports']['6.5.1']
        self.assertEqual(r651['kpar_fix_receipt_status'], 'unverified')
        self.assertEqual(r651['kpar_fix_receipt_dirs'], [])
        self.assertEqual(
            sorted(r651['unverified_kpar_fix_receipt_dirs']),
            sorted(name for name, _ in cases),
        )
        dir_map = {d['name']: d for d in report['install_dirs']}
        for dirname, _ in cases:
            self.assertEqual(dir_map[dirname]['kpar_fix_receipt_status'], 'unverified')
            self.assertIsNone(dir_map[dirname]['kpar_fix_receipt'])
            row = next(line for line in md_text.splitlines() if f'| `{dirname}` |' in line)
            self.assertTrue(row.endswith('| unverified |'), row)
            self.assertNotIn('| verified |', row)
            self.assertNotIn('| yes |', row)

    def test_non_executable_or_non_elf_files_ignored_and_static_markers_distinguished_from_runtime(self):
        d651 = self.app_root / '6.5.1_nvhpc_avx2'
        d651.mkdir(parents=True)
        # 1. Non-executable plain text file named vasp_std mentioning OPTCELL & VTST.
        text_std = d651 / 'vasp_std'
        text_std.write_text('Notes: OPTCELL VTST: version 4.2 chain_stress_ LATTICE_CONSTRAINTS\n', encoding='utf-8')
        text_std.chmod(0o644)
        # 2. Executable shell script (non-ELF) named vasp_gam mentioning OPTCELL & VTST.
        script_gam = d651 / 'vasp_gam'
        script_gam.write_text('#!/bin/sh\necho OPTCELL VTST: version 4.2\n', encoding='utf-8')
        script_gam.chmod(0o755)
        # 3. Non-executable ELF file (0644) named vasp_ncl containing OPTCELL & VTST.
        nonexec_ncl = write_fake_elf(d651 / 'vasp_ncl', [b'OPTCELL', b'VTST: version 4.2', b'chain_stress_'])
        nonexec_ncl.chmod(0o644)

        report = AUDIT.audit_installation(
            app_root=self.app_root,
            module_dir=self.mod_dir,
            build_root=self.build_root,
            catalog_path=CATALOG_JSON,
        )
        d_info = {d['name']: d for d in report['install_dirs']}['6.5.1_nvhpc_avx2']
        self.assertEqual(d_info['binary_count'], 0)
        self.assertEqual(d_info['ignored_non_executable_files'], ['vasp_gam', 'vasp_ncl', 'vasp_std'])
        self.assertFalse(d_info['has_optcell_marker'])
        self.assertFalse(d_info['has_vtst_marker'])
        self.assertFalse(d_info['has_native_lattice_constraints_marker'])
        self.assertFalse(d_info['runtime_validated'])
        for entry in d_info['binaries']:
            self.assertFalse(entry['is_executable_elf'])
            self.assertFalse(entry['optcell_marker'])
            self.assertFalse(entry['vtst_marker'])
            self.assertIsNone(entry['vtst_version'])
            self.assertFalse(entry['runtime_validated'])

        r651 = report['version_reports']['6.5.1']
        self.assertEqual(r651['executable_binary_count'], 0)
        self.assertFalse(r651['optcell_marker_present'])
        self.assertFalse(r651['vtst_marker_present'])
        self.assertFalse(r651['native_lattice_constraints_marker_present'])
        self.assertFalse(r651['runtime_validated'])

        md = AUDIT.format_markdown(report)
        self.assertIn('static binary markers found inside executable ELF files only', md)
        self.assertIn('Runtime functional validation on compute nodes is not performed', md)
        self.assertIn('no (static only)', md)
        row_651 = next(line for line in md.splitlines() if '| `6.5.1_nvhpc_avx2` |' in line)
        self.assertIn('| (none) | vasp_gam, vasp_ncl, vasp_std | no | no |', row_651)
        row_642 = next(line for line in md.splitlines() if '| `6.4.2_nvhpc_avx2` |' in line)
        self.assertIn('| marker_found | marker_found | verified |', row_642)

    def test_works_against_read_only_directories_and_cli_formats(self):
        # Enforce 0550/0440 read-only permissions across app_root to prove zero writes.
        ro_paths = []
        for path in sorted(self.app_root.rglob('*'), reverse=True):
            mode = path.stat().st_mode
            ro_paths.append((path, mode))
            if path.is_dir() or (mode & 0o111):
                path.chmod(0o550)
            else:
                path.chmod(0o440)
        ro_paths.append((self.app_root, self.app_root.stat().st_mode))
        self.app_root.chmod(0o550)

        def restore_modes():
            for path, mode in reversed(ro_paths):
                if path.exists():
                    path.chmod(mode & 0o777)

        self.addCleanup(restore_modes)

        res_json = subprocess.run(
            [
                'bash', str(AUDIT_SH),
                '--app-root', str(self.app_root),
                '--module-dir', str(self.mod_dir),
                '--format', 'json',
            ],
            text=True,
            capture_output=True,
        )
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        parsed = json.loads(res_json.stdout)
        self.assertEqual(parsed['discovered_versions'], ['6.4.2', '6.6.0'])

        res_md = subprocess.run(
            [
                'bash', str(AUDIT_SH),
                '--app-root', str(self.app_root),
                '--module-dir', str(self.mod_dir),
                '--format', 'markdown',
            ],
            text=True,
            capture_output=True,
        )
        self.assertEqual(res_md.returncode, 0, res_md.stderr)
        self.assertIn('# Preinstalled VASP Read-Only Audit', res_md.stdout)
        self.assertIn('#94', res_md.stdout)

        res_ver = subprocess.run(
            ['bash', str(AUDIT_SH), '--check-version', '6.6.0', '--format', 'json'],
            text=True,
            capture_output=True,
        )
        self.assertEqual(res_ver.returncode, 0, res_ver.stderr)
        ver_data = json.loads(res_ver.stdout)
        self.assertEqual(ver_data['version'], '6.6.0')
        self.assertIn(94, ver_data['critical_issue_ids'])

        out = io.StringIO()
        with redirect_stdout(out):
            rc = AUDIT.main(['--check-version', '6.4.2'])
        self.assertEqual(rc, 0)
        self.assertIn('VASP 6.4.2:', out.getvalue())


if __name__ == '__main__':
    unittest.main()
