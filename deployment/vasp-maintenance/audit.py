#!/usr/bin/env python3
"""Read-only capability and known-issues auditor for preinstalled commercial VASP builds.

This utility NEVER modifies any file under /opt, NEVER executes VASP binaries, NEVER
requires VASP source code, and NEVER writes or emits copyrighted VASP source text.
It inspects Tcl modulefiles, binary directories, build-tree layout names, and public
capability markers (VTST banner, OPTCELL vs native LATTICE_CONSTRAINTS, OpenACC/HDF5/
Wannier90 linkage markers, and patch receipt JSON files) and cross-references discovered
versions against ``known_issues_catalog.json``.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

PACKAGE_DIR = Path(__file__).resolve().parent
CATALOG_PATH = PACKAGE_DIR / 'known_issues_catalog.json'
DEFAULT_APP_ROOT = Path('/opt/apps/vasp')
DEFAULT_MODULE_DIR = Path('/opt/modules/modulefiles/apps/vasp')

VERSION_RE = re.compile(r'(\d+)\.(\d+)(?:\.(\d+))?')
VASP_BIN_RE = re.compile(r'^vasp_(?:std|gam|ncl)(?:_[a-zA-Z0-9._-]+)?$')
VTST_BANNER_RE = re.compile(rb'VTST:\s*version\s+([0-9]+(?:\.[0-9]+){1,3})(?=[\s,;()\x00\r\n]|$)')
SET_VASP_VER_RE = re.compile(r'^\s*set\s+vasp_ver\s+"?([0-9]+\.[0-9]+\.[0-9]+)"?', re.MULTILINE)
PREPEND_PATH_RE = re.compile(r'^\s*prepend-path\s+PATH\s+([^\s;#]+)', re.MULTILINE)
MODULE_LOAD_RE = re.compile(r'^\s*module\s+load\s+(.+)$', re.MULTILINE)
MODULE_TOKEN_RE = re.compile(r'^[A-Za-z0-9._/+@-]+$')
TCL_AMBIGUOUS_CHARS = set('"{}[]\\$')
RECEIPT_SCOPE_TOKEN_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
RECEIPT_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
RECEIPT_PATCH_REF_RE = re.compile(r'^[A-Za-z0-9._!/-]{1,32}$')
RECEIPT_BOOL_SUCCESS_KEYS = ('applied', 'success', 'ok', 'verified', 'patched')
RECEIPT_TEXT_OUTCOME_KEYS = ('status', 'outcome', 'result', 'state')
RECEIPT_POSITIVE_OUTCOMES = frozenset({'applied', 'ok', 'passed', 'patched', 'succeeded', 'success', 'verified'})

# Public, non-proprietary capability tokens scanned in compiled ELF binaries.
CAPABILITY_TOKENS = {
    'vtst_chain_stress': b'chain_stress_',
    'vtst_neb_init': b'neb_init_',
    'vtst_dimer_init': b'dimer_init_',
    'optcell_constr': b'OPTCELL',
    'native_lattice_constraints': b'LATTICE_CONSTRAINTS',
    'iconst_constraints': b'ICONST',
    'openacc_gpu': (b'__pgi_uacc_', b'libnccl.so', b'libcufft.so'),
    'hdf5': (b'libhdf5_fortran', b'vaspout.h5'),
    'wannier90': (b'LWANNIER90', b'libwannier'),
    'solvation_vaspsol': (b'LSOL', b'EB_K'),
}


def parse_version_tuple(text):
    match = VERSION_RE.search(str(text))
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def load_catalog(catalog_path=CATALOG_PATH):
    data = json.loads(Path(catalog_path).read_text(encoding='utf-8'))
    if not isinstance(data, dict) or 'known_issues' not in data:
        raise ValueError(f'Invalid VASP known issues catalog: {catalog_path}')
    return data


def issue_affects_version(issue, version_str):
    ver = parse_version_tuple(version_str)
    if ver is None:
        raise ValueError(f'Invalid VASP version: {version_str!r}')
    since_raw = str(issue.get('since', '')).strip().lower()
    fixed_raw = str(issue.get('fixed_in', '')).strip().lower()
    if fixed_raw == 'pbe.64' or since_raw == '-':
        return False
    if since_raw.startswith('<6'):
        since_ver = (5, 0, 0)
    elif since_raw.startswith('>=6'):
        since_ver = (6, 0, 0)
    elif since_raw.startswith('<5'):
        since_ver = (4, 0, 0)
    else:
        since_ver = parse_version_tuple(since_raw)
        if since_ver is None:
            return False
    if ver < since_ver:
        return False
    if fixed_raw == 'open' or 'partial' in fixed_raw:
        return True
    if fixed_raw == '>=6':
        return ver < (6, 0, 0)
    fixed_ver = parse_version_tuple(fixed_raw)
    if fixed_ver is None:
        return True
    return ver < fixed_ver


def matching_issues_for_version(
    version_str,
    catalog,
    *,
    include_non_applicable_platforms=False,
):
    matches = []
    for issue in catalog['known_issues']:
        if not issue_affects_version(issue, version_str):
            continue
        if not include_non_applicable_platforms and issue.get('backport_class') == 'platform_not_applicable':
            continue
        matches.append(issue)
    return matches


def summarize_version_issues(version_str, catalog):
    all_matches = matching_issues_for_version(
        version_str,
        catalog,
        include_non_applicable_platforms=True,
    )
    applicable = [it for it in all_matches if it.get('backport_class') != 'platform_not_applicable']
    by_fixed = {}
    by_class = {}
    by_severity = {}
    for it in applicable:
        by_fixed[it['fixed_in']] = by_fixed.get(it['fixed_in'], 0) + 1
        by_class[it['backport_class']] = by_class.get(it['backport_class'], 0) + 1
        by_severity[it['severity']] = by_severity.get(it['severity'], 0) + 1
    critical_ids = [it['id'] for it in applicable if it['severity'] == 'critical']
    return {
        'version': version_str,
        'total_matching_issues': len(all_matches),
        'applicable_issues': len(applicable),
        'non_applicable_platform_issues': len(all_matches) - len(applicable),
        'critical_issue_ids': critical_ids,
        'by_fixed_in': dict(sorted(by_fixed.items())),
        'by_backport_class': dict(sorted(by_class.items())),
        'by_severity': dict(sorted(by_severity.items())),
        'vtst_guidance': catalog.get('vtst_releases', {}).get(version_str),
    }


def validate_kpar_fix_receipt(raw):
    """Validate and project an SCF_KPAR_FIX.json payload onto a closed shareable schema.

    Requires ``known_issue == 66`` AND explicit positive evidence that the patch succeeded
    (e.g. ``status: "applied"`` or ``applied: true``), while rejecting any explicit failure
    or error indicator. Arbitrary local keys (such as free-form notes, hostnames, or operator
    names) are dropped. Invalid, failed, or unsubstantiated payloads return
    ``('unverified', None)``.
    """
    if not isinstance(raw, dict):
        return ('unverified', None)
    known_issue = raw.get('known_issue')
    if isinstance(known_issue, bool) or known_issue != 66:
        return ('unverified', None)

    # Reject any explicit error or failure indicator anywhere in the receipt.
    for err_key in ('error', 'errors', 'failure', 'failure_reason'):
        if err_key in raw and raw[err_key] not in (None, False, '', [], {}):
            return ('unverified', None)
    if 'failed' in raw and raw['failed'] is not False:
        return ('unverified', None)

    confirmed_success = False
    for bool_key in RECEIPT_BOOL_SUCCESS_KEYS:
        if bool_key in raw:
            val = raw[bool_key]
            if val is True:
                confirmed_success = True
            else:
                return ('unverified', None)

    for text_key in RECEIPT_TEXT_OUTCOME_KEYS:
        if text_key in raw:
            val = raw[text_key]
            if not isinstance(val, str):
                return ('unverified', None)
            normalized = val.strip().lower()
            if normalized in RECEIPT_POSITIVE_OUTCOMES:
                confirmed_success = True
            else:
                return ('unverified', None)

    if not confirmed_success:
        return ('unverified', None)

    sanitized = {'known_issue': 66, 'status': 'applied'}

    if 'scope' in raw and raw['scope'] is not None:
        scope_val = raw['scope']
        if isinstance(scope_val, str):
            if not RECEIPT_SCOPE_TOKEN_RE.fullmatch(scope_val):
                return ('unverified', None)
            sanitized['scope'] = scope_val
        elif isinstance(scope_val, list) and scope_val and all(
            isinstance(item, str) and RECEIPT_SCOPE_TOKEN_RE.fullmatch(item)
            for item in scope_val
        ):
            sanitized['scope'] = list(scope_val)
        else:
            return ('unverified', None)

    if 'applied_date' in raw and raw['applied_date'] is not None:
        date_val = raw['applied_date']
        if not isinstance(date_val, str) or not RECEIPT_DATE_RE.fullmatch(date_val):
            return ('unverified', None)
        sanitized['applied_date'] = date_val

    if 'patch_refs' in raw and raw['patch_refs'] is not None:
        refs = raw['patch_refs']
        if not isinstance(refs, list) or not refs or not all(
            isinstance(item, str) and RECEIPT_PATCH_REF_RE.fullmatch(item)
            for item in refs
        ):
            return ('unverified', None)
        sanitized['patch_refs'] = list(refs)

    return ('verified', sanitized)


def scan_binary_capabilities(binary_path, *, chunk_size=1024 * 1024):
    """Stream-scan a VASP file read-only for SHA-256 and static ELF capability markers.

    Static capability markers are evaluated ONLY on regular executable ELF binaries
    (``is_elf and executable``). Non-executable or non-ELF files are never credited with
    installed binary markers, and static markers are explicitly distinguished from runtime
    functional validation.
    """
    path = Path(binary_path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f'Not a regular file: {path}')

    executable = bool(info.st_mode & 0o111)
    digest = hashlib.sha256()
    found_tokens = set()
    vtst_version = None
    is_elf = False

    flat_tokens = {}
    for cap, spec in CAPABILITY_TOKENS.items():
        flat_tokens[cap] = (spec,) if isinstance(spec, bytes) else spec

    max_tail = 128
    tail = b''
    first_chunk = True
    scan_markers = False
    with path.open('rb') as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            if first_chunk:
                is_elf = chunk.startswith(b'\x7fELF')
                scan_markers = bool(is_elf and executable)
                first_chunk = False
            digest.update(chunk)
            if scan_markers:
                window = tail + chunk
                for cap, patterns in flat_tokens.items():
                    if cap in found_tokens:
                        continue
                    if any(pat in window for pat in patterns):
                        found_tokens.add(cap)
                if vtst_version is None:
                    match = VTST_BANNER_RE.search(window)
                    if match:
                        vtst_version = match.group(1).decode('ascii')
                tail = window[-max_tail:]

    is_executable_elf = bool(is_elf and executable)
    vtst_marker = is_executable_elf and (
        vtst_version is not None
        or 'vtst_neb_init' in found_tokens
        or 'vtst_dimer_init' in found_tokens
        or 'vtst_chain_stress' in found_tokens
    )
    return {
        'name': path.name,
        'path': str(path),
        'size_bytes': info.st_size,
        'mode': f'{stat.S_IMODE(info.st_mode):04o}',
        'executable': executable,
        'is_elf': is_elf,
        'is_executable_elf': is_executable_elf,
        'sha256': digest.hexdigest(),
        'runtime_validated': False,
        'vtst_marker': vtst_marker,
        'vtst_version': vtst_version if is_executable_elf else None,
        'optcell_marker': is_executable_elf and ('optcell_constr' in found_tokens),
        'native_lattice_constraints_marker': (
            is_executable_elf and ('native_lattice_constraints' in found_tokens)
        ),
        'iconst_marker': is_executable_elf and ('iconst_constraints' in found_tokens),
        'openacc_gpu_marker': is_executable_elf and ('openacc_gpu' in found_tokens),
        'hdf5_marker': is_executable_elf and ('hdf5' in found_tokens),
        'wannier90_marker': is_executable_elf and ('wannier90' in found_tokens),
        'solvation_marker': is_executable_elf and ('solvation_vaspsol' in found_tokens),
    }


def parse_vasp_modulefile(module_path, *, app_root=DEFAULT_APP_ROOT):
    """Parse shareable structured metadata from a VASP Tcl modulefile without executing Tcl."""
    path = Path(module_path)
    text = path.read_text(encoding='utf-8', errors='replace')
    ver_match = SET_VASP_VER_RE.search(text)
    if ver_match:
        vasp_ver = ver_match.group(1)
    else:
        vt = parse_version_tuple(path.name)
        vasp_ver = f'{vt[0]}.{vt[1]}.{vt[2]}' if vt else None

    loaded = []
    for match in MODULE_LOAD_RE.finditer(text):
        # Stop at the first Tcl command separator ';' and comment '#' so subsequent same-line
        # commands (such as `; module-whatis "..."`) never leak into dependency tokens.
        # Omit the entry completely if quoting/substitution characters make boundaries ambiguous.
        cmd_body = match.group(1).split(';', 1)[0].split('#', 1)[0].strip()
        if not cmd_body or any(ch in TCL_AMBIGUOUS_CHARS for ch in cmd_body):
            continue
        tokens = cmd_body.split()
        if all(MODULE_TOKEN_RE.fullmatch(token) for token in tokens):
            loaded.extend(tokens)

    raw_paths = [m.group(1).strip() for m in PREPEND_PATH_RE.finditer(text)]
    resolved_dirs = []
    simd_auto = '${avx_flag}' in text or '$avx_flag' in text
    for raw in raw_paths:
        expanded = raw.replace('${vasp_ver}', vasp_ver or '')
        if '${avx_flag}' in expanded or '$avx_flag' in expanded:
            for simd in ('avx2', 'avx512'):
                candidate = expanded.replace('${avx_flag}', simd).replace('$avx_flag', simd)
                resolved_dirs.append(candidate)
        else:
            resolved_dirs.append(expanded)

    # Remap default /opt/apps/vasp prefix when auditing a staged/offline --app-root.
    remapped_dirs = []
    app_root_str = str(Path(app_root))
    default_prefix = str(DEFAULT_APP_ROOT)
    for d in resolved_dirs:
        if app_root_str != default_prefix and d.startswith(default_prefix + '/'):
            remapped_dirs.append(app_root_str + d[len(default_prefix):])
        else:
            remapped_dirs.append(d)

    return {
        'module': f'vasp/{path.name}',
        'file': str(path),
        'vasp_version': vasp_ver,
        'simd_auto': simd_auto,
        'dependencies': loaded,
        'target_dirs': remapped_dirs,
    }


def audit_installation(
    *,
    app_root=DEFAULT_APP_ROOT,
    module_dir=DEFAULT_MODULE_DIR,
    build_root=None,
    catalog_path=CATALOG_PATH,
):
    """Run a strictly read-only audit across VASP modulefiles, binaries, and build trees."""
    catalog = load_catalog(catalog_path)
    app_root = Path(app_root)
    module_dir = Path(module_dir)
    build_root = Path(build_root) if build_root is not None else (app_root / 'build')

    modules = []
    discovered_versions = set()
    if module_dir.is_dir():
        for entry in sorted(module_dir.iterdir(), key=lambda p: p.name):
            if entry.name.startswith('.') or not entry.is_file():
                continue
            parsed = parse_vasp_modulefile(entry, app_root=app_root)
            parsed['missing_target_dirs'] = [
                d for d in parsed['target_dirs'] if not Path(d).is_dir()
            ]
            modules.append(parsed)
            if parsed['vasp_version']:
                discovered_versions.add(parsed['vasp_version'])

    install_dirs = []
    if app_root.is_dir():
        for entry in sorted(app_root.iterdir(), key=lambda p: p.name):
            if entry.name.startswith('.') or entry.name == 'build' or not entry.is_dir():
                continue
            vt = parse_version_tuple(entry.name)
            ver_str = f'{vt[0]}.{vt[1]}.{vt[2]}' if vt else None
            if ver_str:
                discovered_versions.add(ver_str)
            binaries = []
            for child in sorted(entry.iterdir(), key=lambda p: p.name):
                if child.is_symlink() or not child.is_file():
                    continue
                if VASP_BIN_RE.fullmatch(child.name):
                    binaries.append(scan_binary_capabilities(child))
            executable_binaries = [b for b in binaries if b['is_executable_elf']]
            ignored_non_exec = [b['name'] for b in binaries if not b['is_executable_elf']]

            kpar_receipt_path = entry / 'SCF_KPAR_FIX.json'
            kpar_receipt_status = 'absent'
            kpar_receipt = None
            if os.path.lexists(kpar_receipt_path):
                if kpar_receipt_path.is_symlink() or not kpar_receipt_path.is_file():
                    kpar_receipt_status = 'unverified'
                else:
                    try:
                        raw_receipt = json.loads(kpar_receipt_path.read_text(encoding='utf-8'))
                    except (OSError, ValueError):
                        kpar_receipt_status = 'unverified'
                    else:
                        kpar_receipt_status, kpar_receipt = validate_kpar_fix_receipt(raw_receipt)

            install_dirs.append({
                'name': entry.name,
                'path': str(entry),
                'vasp_version': ver_str,
                'binary_count': len(executable_binaries),
                'ignored_non_executable_files': ignored_non_exec,
                'binaries': binaries,
                'runtime_validated': False,
                'has_vtst_marker': any(b['vtst_marker'] for b in executable_binaries),
                'has_optcell_marker': any(b['optcell_marker'] for b in executable_binaries),
                'has_native_lattice_constraints_marker': any(
                    b['native_lattice_constraints_marker'] for b in executable_binaries
                ),
                'kpar_fix_receipt_status': kpar_receipt_status,
                'kpar_fix_receipt': kpar_receipt,
            })

    build_trees = []
    build_variants_by_version = {}
    if build_root.is_dir():
        for entry in sorted(build_root.iterdir(), key=lambda p: p.name):
            if entry.name.startswith('.') or not entry.is_dir():
                continue
            vt = parse_version_tuple(entry.name)
            ver_str = f'{vt[0]}.{vt[1]}.{vt[2]}' if vt else None
            if ver_str:
                discovered_versions.add(ver_str)
                variant = 'vanilla'
                low = entry.name.lower()
                if '_vtst' in low:
                    variant = 'vtst'
                elif '_constr' in low:
                    variant = 'constr'
                build_variants_by_version.setdefault(ver_str, []).append(variant)
            build_trees.append({
                'name': entry.name,
                'path': str(entry),
                'vasp_version': ver_str,
            })

    sorted_versions = sorted(discovered_versions, key=parse_version_tuple)
    version_reports = {}
    for ver in sorted_versions:
        ver_dirs = [d for d in install_dirs if d['vasp_version'] == ver]
        report = summarize_version_issues(ver, catalog)
        report['install_dir_count'] = len(ver_dirs)
        report['executable_binary_count'] = sum(d['binary_count'] for d in ver_dirs)
        report['runtime_validated'] = False
        report['vtst_marker_present'] = any(d['has_vtst_marker'] for d in ver_dirs)
        report['optcell_marker_present'] = any(d['has_optcell_marker'] for d in ver_dirs)
        report['native_lattice_constraints_marker_present'] = any(
            d['has_native_lattice_constraints_marker'] for d in ver_dirs
        )
        verified_kpar_dirs = [
            d['name'] for d in ver_dirs if d['kpar_fix_receipt_status'] == 'verified'
        ]
        unverified_kpar_dirs = [
            d['name'] for d in ver_dirs if d['kpar_fix_receipt_status'] == 'unverified'
        ]
        report['kpar_fix_receipt_dirs'] = verified_kpar_dirs
        report['unverified_kpar_fix_receipt_dirs'] = unverified_kpar_dirs
        if verified_kpar_dirs and unverified_kpar_dirs:
            report['kpar_fix_receipt_status'] = 'mixed_verified_and_unverified'
        elif verified_kpar_dirs:
            report['kpar_fix_receipt_status'] = 'verified'
        elif unverified_kpar_dirs:
            report['kpar_fix_receipt_status'] = 'unverified'
        else:
            report['kpar_fix_receipt_status'] = 'absent'
        report['build_tree_variants'] = sorted(set(build_variants_by_version.get(ver, [])))
        version_reports[ver] = report

    return {
        'schema_version': 2,
        'read_only': True,
        'inspection_mode': 'static_binary_markers_only',
        'runtime_validated': False,
        'app_root': str(app_root),
        'module_dir': str(module_dir),
        'build_root': str(build_root),
        'discovered_versions': sorted_versions,
        'modules': modules,
        'install_dirs': install_dirs,
        'build_trees': build_trees,
        'version_reports': version_reports,
    }


def _format_receipt_status(status):
    if status == 'verified':
        return 'verified'
    if status == 'unverified':
        return 'unverified'
    return 'no'


def format_markdown(report):
    lines = [
        '# Preinstalled VASP Read-Only Audit',
        '',
        '> Note: Capability columns reflect static binary markers found inside executable ELF files only. '
        'Runtime functional validation on compute nodes is not performed by this read-only audit.',
        '',
        f'- App root: `{report["app_root"]}`',
        f'- Module dir: `{report["module_dir"]}`',
        f'- Discovered versions: {", ".join(report["discovered_versions"]) or "(none)"}',
        f'- Inspection mode: `{report["inspection_mode"]}` (`runtime_validated=false`)',
        '',
        '## Per-Version Static Binary Markers and Known Issues Summary',
        '',
        '| Version | Install Dirs | Executable ELF Binaries | VTST Marker (ELF) | OPTCELL Marker (ELF) | Native `LATTICE_CONSTRAINTS` Marker (ELF) | Runtime Validated | KPAR Receipt | Build Trees | Applicable Known Issues | Critical IDs |',
        '| --- | ---: | ---: | --- | --- | --- | --- | --- | --- | ---: | --- |',
    ]
    for ver, vr in report['version_reports'].items():
        crit = ', '.join(f'#{i}' for i in vr['critical_issue_ids']) or '-'
        trees = ', '.join(vr['build_tree_variants']) or '-'
        kpar_label = vr['kpar_fix_receipt_status']
        if kpar_label == 'absent':
            kpar_label = 'no'
        lines.append(
            f'| `{ver}` | {vr["install_dir_count"]} | {vr["executable_binary_count"]} | '
            f'{"marker_found" if vr["vtst_marker_present"] else "no"} | '
            f'{"marker_found" if vr["optcell_marker_present"] else "no"} | '
            f'{"marker_found" if vr["native_lattice_constraints_marker_present"] else "no"} | '
            f'no (static only) | {kpar_label} | '
            f'{trees} | {vr["applicable_issues"]} | {crit} |'
        )
    if report['install_dirs']:
        lines.extend([
            '',
            '## Installed Binary Directories',
            '',
            '| Directory | Version | Executable ELF Binaries | Ignored Non-Executable/Non-ELF | VTST Marker (ELF) | OPTCELL Marker (ELF) | KPAR Receipt |',
            '| --- | --- | --- | --- | --- | --- | --- |',
        ])
        for d in report['install_dirs']:
            exec_names = ', '.join(
                b['name'] for b in d['binaries'] if b['is_executable_elf']
            ) or '(none)'
            ignored_names = ', '.join(d['ignored_non_executable_files']) or '-'
            lines.append(
                f'| `{d["name"]}` | `{d["vasp_version"] or "?"}` | {exec_names} | {ignored_names} | '
                f'{"marker_found" if d["has_vtst_marker"] else "no"} | '
                f'{"marker_found" if d["has_optcell_marker"] else "no"} | '
                f'{_format_receipt_status(d["kpar_fix_receipt_status"])} |'
            )
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-root', type=Path, default=DEFAULT_APP_ROOT)
    parser.add_argument('--module-dir', type=Path, default=DEFAULT_MODULE_DIR)
    parser.add_argument('--build-root', type=Path, default=None)
    parser.add_argument('--catalog', type=Path, default=CATALOG_PATH)
    parser.add_argument(
        '--check-version',
        help='Query official known-issues summary for a single VASP version without reading /opt.',
    )
    parser.add_argument('--format', choices=('json', 'markdown'), default='markdown')
    args = parser.parse_args(argv)
    try:
        if args.check_version:
            catalog = load_catalog(args.catalog)
            summary = summarize_version_issues(args.check_version, catalog)
            if args.format == 'json':
                print(json.dumps(summary, indent=2, ensure_ascii=False))
            else:
                crit = ', '.join(f'#{i}' for i in summary['critical_issue_ids']) or 'none'
                print(
                    f'VASP {summary["version"]}: applicable_issues={summary["applicable_issues"]} '
                    f'(total={summary["total_matching_issues"]}, '
                    f'non_applicable_platform={summary["non_applicable_platform_issues"]}), '
                    f'critical={crit}'
                )
            return 0
        report = audit_installation(
            app_root=args.app_root,
            module_dir=args.module_dir,
            build_root=args.build_root,
            catalog_path=args.catalog,
        )
        if args.format == 'json':
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(format_markdown(report))
        return 0
    except (OSError, ValueError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
