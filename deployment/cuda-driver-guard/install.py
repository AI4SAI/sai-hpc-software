#!/usr/bin/env python3
"""Install, verify, or remove NVIDIA driver compatibility guards in CUDA Tcl modulefiles.

Each managed block reads the node's running NVIDIA kernel driver version natively
from ``/sys/module/nvidia/version`` (falling back to ``/proc/driver/nvidia/version``)
only during ``module load``—with no subprocesses, no GPU wake-up, and no effect on
``show``, ``help``, ``whatis``, ``unload``, Lmod cache generation, or CPU-only/login
nodes without a loaded NVIDIA driver.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

BEGIN_MARKER = '# BEGIN SAI CUDA DRIVER GUARD'
END_MARKER = '# END SAI CUDA DRIVER GUARD'
ADDED_NEWLINE = '# Guard supplied the header newline\n'
DEFAULT_MODULE_DIR = Path('/opt/modules/modulefiles/devtools/cuda')
DEFAULT_DRIVER_VERSION_FILES = (
    '/sys/module/nvidia/version',
    '/proc/driver/nvidia/version',
)

# Toolkit driver versions from NVIDIA release notes, used as conservative
# site thresholds. They are not minor-version compatibility or JIT minima.
# Two-part module names (e.g. "12.4") normalize to their GA release ("12.4.0").
# Unknown point/update releases never fall back silently to a lower GA threshold.
CUDA_RELEASE_SPECS = {
    '11.8.0': ('520.61.05', '7.8'),
    '12.0.0': ('525.60.13', '8.0'),
    '12.0.1': ('525.85.12', '8.0'),
    '12.1.0': ('530.30.02', '8.1'),
    '12.1.1': ('530.30.02', '8.1'),
    '12.2.0': ('535.54.03', '8.2'),
    '12.2.1': ('535.86.09', '8.2'),
    '12.2.2': ('535.104.05', '8.2'),
    '12.3.0': ('545.23.06', '8.3'),
    '12.3.1': ('545.23.08', '8.3'),
    '12.3.2': ('545.23.08', '8.3'),
    '12.4.0': ('550.54.14', '8.4'),
    '12.4.1': ('550.54.15', '8.4'),
    '12.5.0': ('555.42.02', '8.5'),
    '12.5.1': ('555.42.06', '8.5'),
    '12.6.0': ('560.28.03', '8.5'),
    '12.6.1': ('560.35.03', '8.5'),
    '12.6.2': ('560.35.03', '8.5'),
    '12.6.3': ('560.35.05', '8.5'),
    '12.8.0': ('570.26', '8.7'),
    '12.8.1': ('570.124.06', '8.7'),
    '12.8.2': ('570.211.01', '8.7'),
    '12.9.0': ('575.51.03', '8.8'),
    '12.9.1': ('575.57.08', '8.8'),
    '12.9.2': ('575.57.08', '8.8'),
    '13.0.0': ('580.65.06', '9.0'),
    '13.1.0': ('590.44.01', '9.1'),
}
# Minimum host driver required when NVIDIA CUDA Forward Compatibility libraries
# (libcuda.so.1 + libnvidia-ptxjitcompiler.so.1) are explicitly configured.
FORWARD_COMPAT_FLOOR_BY_MAJOR = {
    12: '525.60.13',
}
# Application modules on older-driver GPU nodes may depend on cuda/12.9.1 via
# precompiled SASS or explicit forward-compatibility libraries. Keep it deferred
# during default auto-discovery; administrators can opt in with --version 12.9.1
# (defaulting to warn policy) or --include-app-runtime.
APP_RUNTIME_CUDA_VERSIONS = frozenset(('12.9.1',))
VALID_POLICIES = ('block', 'warn')
VERSION_RE = re.compile(r'^([0-9]+)\.([0-9]+)(?:\.([0-9]+))?$')


def parse_version(text, *, label='version'):
    if not isinstance(text, str):
        raise ValueError(f'Invalid {label}: {text!r}')
    match = VERSION_RE.fullmatch(text.strip())
    if not match:
        raise ValueError(f'Invalid {label}: {text!r}')
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def normalize_release(cuda_version):
    major, minor, patch = parse_version(cuda_version, label='CUDA version')
    return f'{major}.{minor}.{patch}'


def tcl_quote(value):
    if not isinstance(value, str) or '\0' in value:
        raise ValueError('Tcl argument must be a NUL-free string')
    for old, new in (
        ('\\', '\\\\'),
        ('"', '\\"'),
        ('$', '\\$'),
        ('[', '\\['),
        (']', '\\]'),
        ('{', '\\{'),
        ('}', '\\}'),
        ('\n', '\\n'),
        ('\r', '\\r'),
        ('\t', '\\t'),
    ):
        value = value.replace(old, new)
    return '"' + value + '"'


def requirement_for(cuda_version, *, min_driver=None, ptx_version=None):
    major, minor, _ = parse_version(cuda_version, label='CUDA version')
    release = normalize_release(cuda_version)
    ga_key = f'{major}.{minor}.0'
    if min_driver is not None:
        parse_version(min_driver, label='minimum driver version')
        resolved_driver = min_driver.strip()
        if ptx_version is not None:
            resolved_ptx = ptx_version.strip()
        elif release in CUDA_RELEASE_SPECS:
            resolved_ptx = CUDA_RELEASE_SPECS[release][1]
        elif ga_key in CUDA_RELEASE_SPECS:
            resolved_ptx = CUDA_RELEASE_SPECS[ga_key][1]
        else:
            resolved_ptx = ''
        if resolved_ptx:
            parse_version(resolved_ptx, label='PTX ISA version')
        return resolved_driver, resolved_ptx
    if release not in CUDA_RELEASE_SPECS:
        raise ValueError(
            f'Unsupported CUDA release {cuda_version!r}: no built-in NVIDIA minimum driver '
            'mapping for this exact update release. Pass --min-driver explicitly to configure it.'
        )
    resolved_driver, spec_ptx = CUDA_RELEASE_SPECS[release]
    resolved_ptx = ptx_version.strip() if ptx_version is not None else spec_ptx
    parse_version(resolved_ptx, label='PTX ISA version')
    return resolved_driver, resolved_ptx


def _validate_compat_dir(compat_dir, major):
    if compat_dir is None:
        return None
    if major not in FORWARD_COMPAT_FLOOR_BY_MAJOR:
        supported = ', '.join(str(ver) for ver in sorted(FORWARD_COMPAT_FLOOR_BY_MAJOR))
        raise ValueError(
            f'--compat-dir is only supported for CUDA major version(s) {supported}; '
            f'got CUDA major {major}.'
        )
    text = str(compat_dir)
    if not text.startswith('/') or text.startswith('//') or '..' in Path(text).parts:
        raise ValueError(f'Forward-compatibility directory must be a clean absolute path: {text}')
    return text.rstrip('/') or '/'


def render_guard_block(
    cuda_version,
    *,
    policy='block',
    min_driver=None,
    ptx_version=None,
    compat_dir=None,
    driver_version_files=DEFAULT_DRIVER_VERSION_FILES,
):
    """Render the self-contained Tcl managed guard block for one CUDA module."""
    major, minor, _ = parse_version(cuda_version, label='CUDA version')
    normalized_target = normalize_release(cuda_version)
    if policy not in VALID_POLICIES:
        raise ValueError(f'Unsupported guard policy {policy!r}; expected one of {VALID_POLICIES}')
    req_driver, ptx_isa = requirement_for(cuda_version, min_driver=min_driver, ptx_version=ptx_version)
    r0, r1, r2 = parse_version(req_driver, label='minimum driver version')
    compat_path = _validate_compat_dir(compat_dir, major)
    if (
        not isinstance(driver_version_files, (list, tuple))
        or len(driver_version_files) != 2
        or any(not isinstance(path, str) or not path.startswith('/') for path in driver_version_files)
    ):
        raise ValueError('driver_version_files must provide two absolute paths (sysfs, procfs)')
    sysfs_path, procfs_path = driver_version_files

    native_series = {}
    for release, (drv, ptx) in CUDA_RELEASE_SPECS.items():
        rmaj, rmin, rpat = parse_version(release)
        if rpat == 0:
            native_series[f'{rmaj}.{rmin}'] = (drv, ptx)
    native_rows = []
    for series, (drv, ptx) in sorted(
        native_series.items(),
        key=lambda item: parse_version(item[1][0]),
        reverse=True,
    ):
        d0, d1, d2 = parse_version(drv)
        native_rows.append(f'                    {{{d0} {d1} {d2} "CUDA {series} / PTX {ptx}"}}')

    # Share the exact same per-release threshold map between guard and recommender.
    release_reqs = {rel: drv for rel, (drv, _) in CUDA_RELEASE_SPECS.items()}
    release_reqs[normalized_target] = req_driver
    req_items = []
    for rel, drv in sorted(release_reqs.items(), key=lambda item: parse_version(item[0])):
        d0, d1, d2 = parse_version(drv)
        req_items.append(f'{rel} {{{d0} {d1} {d2}}}')

    cuda_series = f'{major}.{minor}'
    ptx_label = f'CUDA {cuda_series} / PTX {ptx_isa}' if ptx_isa else f'CUDA {cuda_series}'
    override_note = (
        f'For intentional SASS-only CUDA {major} minor-version compatibility or offline compilation, '
        'set SAI_CUDA_DRIVER_CHECK=warn (or off) and reload.'
    )

    compat_lines = []
    if compat_path is not None:
        f0, f1, f2 = parse_version(FORWARD_COMPAT_FLOOR_BY_MAJOR[major])
        compat_lines = [
            '            if {!$sai_cuda_guard_ok} {',
            f'                set sai_cuda_guard_compat {tcl_quote(compat_path)}',
            f'                if {{($sai_cuda_guard_h0 > {f0} || ($sai_cuda_guard_h0 == {f0} && ($sai_cuda_guard_h1 > {f1} || ($sai_cuda_guard_h1 == {f1} && $sai_cuda_guard_h2 >= {f2})))) && [file isfile [file join $sai_cuda_guard_compat libcuda.so.1]] && [file readable [file join $sai_cuda_guard_compat libcuda.so.1]] && [file isfile [file join $sai_cuda_guard_compat libnvidia-ptxjitcompiler.so.1]] && [file readable [file join $sai_cuda_guard_compat libnvidia-ptxjitcompiler.so.1]]}} {{',
            '                    set sai_cuda_guard_ok 1',
            '                }',
            '            }',
        ]

    lines = [
        BEGIN_MARKER,
        f'# Managed by deployment/cuda-driver-guard/install.py (cuda/{cuda_version}, min_driver={req_driver}, policy={policy})',
        'if {[module-info mode load]} {',
        f'    set sai_cuda_guard_policy {tcl_quote(policy)}',
        '    set sai_cuda_guard_env_policy ""',
        '    if {[info exists env(SAI_CUDA_DRIVER_CHECK)]} {',
        '        set sai_cuda_guard_env_policy [string tolower [string trim $env(SAI_CUDA_DRIVER_CHECK)]]',
        '    }',
        '    if {$sai_cuda_guard_env_policy eq "off"} {',
        '        set sai_cuda_guard_policy "off"',
        '    } elseif {$sai_cuda_guard_env_policy eq "warn" || $sai_cuda_guard_env_policy eq "block"} {',
        '        set sai_cuda_guard_policy $sai_cuda_guard_env_policy',
        '    } elseif {$sai_cuda_guard_env_policy ne ""} {',
        '        puts stderr "WARNING: Ignoring invalid SAI_CUDA_DRIVER_CHECK=$env(SAI_CUDA_DRIVER_CHECK) (expected block, warn, or off); using $sai_cuda_guard_policy."',
        '    }',
        '    if {$sai_cuda_guard_policy ne "off"} {',
        '        set sai_cuda_guard_driver ""',
        f'        set sai_cuda_guard_sysfs {tcl_quote(sysfs_path)}',
        '        if {[file isfile $sai_cuda_guard_sysfs] && [file readable $sai_cuda_guard_sysfs]} {',
        '            if {![catch {open $sai_cuda_guard_sysfs r} sai_cuda_guard_fd]} {',
        '                set sai_cuda_guard_raw ""',
        '                catch {set sai_cuda_guard_raw [read $sai_cuda_guard_fd]}',
        '                catch {close $sai_cuda_guard_fd}',
        '                if {[regexp {^[[:space:]]*([0-9]+\\.[0-9]+(?:\\.[0-9]+)?)(?:[[:space:]]|$)} $sai_cuda_guard_raw -> sai_cuda_guard_match]} {',
        '                    set sai_cuda_guard_driver $sai_cuda_guard_match',
        '                }',
        '            }',
        '        }',
        f'        set sai_cuda_guard_procfs {tcl_quote(procfs_path)}',
        '        if {$sai_cuda_guard_driver eq "" && [file isfile $sai_cuda_guard_procfs] && [file readable $sai_cuda_guard_procfs]} {',
        '            if {![catch {open $sai_cuda_guard_procfs r} sai_cuda_guard_fd]} {',
        '                set sai_cuda_guard_raw ""',
        '                catch {set sai_cuda_guard_raw [read $sai_cuda_guard_fd]}',
        '                catch {close $sai_cuda_guard_fd}',
        '                foreach sai_cuda_guard_line [split $sai_cuda_guard_raw "\\n"] {',
        '                    set sai_cuda_guard_idx [string first "Kernel Module" $sai_cuda_guard_line]',
        '                    if {$sai_cuda_guard_idx >= 0} {',
        '                        set sai_cuda_guard_tail [string range $sai_cuda_guard_line [expr {$sai_cuda_guard_idx + 13}] end]',
        '                        foreach sai_cuda_guard_tok [split $sai_cuda_guard_tail " \\t"] {',
        '                            if {[regexp {^[0-9]+\\.[0-9]+(?:\\.[0-9]+)?$} $sai_cuda_guard_tok]} {',
        '                                set sai_cuda_guard_driver $sai_cuda_guard_tok',
        '                                break',
        '                            }',
        '                        }',
        '                        if {$sai_cuda_guard_driver ne ""} {break}',
        '                    }',
        '                }',
        '            }',
        '        }',
        '        if {$sai_cuda_guard_driver ne ""} {',
        '            set sai_cuda_guard_split [split $sai_cuda_guard_driver .]',
        '            set sai_cuda_guard_h0 0; set sai_cuda_guard_h1 0; set sai_cuda_guard_h2 0',
        '            scan [lindex $sai_cuda_guard_split 0] %d sai_cuda_guard_h0',
        '            scan [lindex $sai_cuda_guard_split 1] %d sai_cuda_guard_h1',
        '            if {[llength $sai_cuda_guard_split] >= 3} {',
        '                scan [lindex $sai_cuda_guard_split 2] %d sai_cuda_guard_h2',
        '            }',
        '            set sai_cuda_guard_ok 0',
        f'            if {{$sai_cuda_guard_h0 > {r0} || ($sai_cuda_guard_h0 == {r0} && ($sai_cuda_guard_h1 > {r1} || ($sai_cuda_guard_h1 == {r1} && $sai_cuda_guard_h2 >= {r2})))}} {{',
        '                set sai_cuda_guard_ok 1',
        '            }',
        *compat_lines,
        '            if {!$sai_cuda_guard_ok} {',
        '                set sai_cuda_guard_native "CUDA < 11.8"',
        '                foreach sai_cuda_guard_row {',
        *native_rows,
        '                } {',
        '                    lassign $sai_cuda_guard_row sai_cuda_guard_r0 sai_cuda_guard_r1 sai_cuda_guard_r2 sai_cuda_guard_label',
        '                    if {$sai_cuda_guard_h0 > $sai_cuda_guard_r0 || ($sai_cuda_guard_h0 == $sai_cuda_guard_r0 && ($sai_cuda_guard_h1 > $sai_cuda_guard_r1 || ($sai_cuda_guard_h1 == $sai_cuda_guard_r1 && $sai_cuda_guard_h2 >= $sai_cuda_guard_r2)))} {',
        '                        set sai_cuda_guard_native $sai_cuda_guard_label',
        '                        break',
        '                    }',
        '                }',
        '                set sai_cuda_guard_family "cuda"',
        '                if {![catch {module-info name} sai_cuda_guard_modname]} {',
        '                    set sai_cuda_guard_parent [file dirname $sai_cuda_guard_modname]',
        '                    if {$sai_cuda_guard_parent ne "." && $sai_cuda_guard_parent ne "/"} {',
        '                        set sai_cuda_guard_family $sai_cuda_guard_parent',
        '                    }',
        '                }',
        '                set sai_cuda_guard_dir ""',
        '                if {[info exists ModulesCurrentModulefile] && $ModulesCurrentModulefile ne ""} {',
        '                    set sai_cuda_guard_dir [file dirname $ModulesCurrentModulefile]',
        '                } elseif {[info script] ne ""} {',
        '                    set sai_cuda_guard_dir [file dirname [info script]]',
        '                }',
        '                set sai_cuda_guard_best ""',
        '                set sai_cuda_guard_best_key {-1 -1 -1}',
        '                if {$sai_cuda_guard_dir ne "" && [file isdirectory $sai_cuda_guard_dir]} {',
        '                    set sai_cuda_guard_reqs {' + ' '.join(req_items) + '}',
        '                    foreach sai_cuda_guard_entry [glob -nocomplain -tails -directory $sai_cuda_guard_dir *] {',
        '                        if {![regexp {^([0-9]+)\\.([0-9]+)(?:\\.([0-9]+))?(?:\\.lua)?$} $sai_cuda_guard_entry -> sai_cuda_guard_c0 sai_cuda_guard_c1 sai_cuda_guard_c2]} {',
        '                            continue',
        '                        }',
        '                        set sai_cuda_guard_cand_ver $sai_cuda_guard_entry',
        '                        regsub {\\.lua$} $sai_cuda_guard_cand_ver "" sai_cuda_guard_cand_ver',
        '                        set sai_cuda_guard_cand_path [file join $sai_cuda_guard_dir $sai_cuda_guard_entry]',
        '                        if {![file isfile $sai_cuda_guard_cand_path] || ![file readable $sai_cuda_guard_cand_path]} {',
        '                            continue',
        '                        }',
        '                        set sai_cuda_guard_real $sai_cuda_guard_cand_path',
        '                        set sai_cuda_guard_hops 0',
        '                        while {$sai_cuda_guard_hops < 8 && ![catch {file type $sai_cuda_guard_real} sai_cuda_guard_ftype] && $sai_cuda_guard_ftype eq "link"} {',
        '                            if {[catch {file readlink $sai_cuda_guard_real} sai_cuda_guard_lnk]} {break}',
        '                            if {[file pathtype $sai_cuda_guard_lnk] eq "relative"} {',
        '                                set sai_cuda_guard_real [file normalize [file join [file dirname $sai_cuda_guard_real] $sai_cuda_guard_lnk]]',
        '                            } else {',
        '                                set sai_cuda_guard_real [file normalize $sai_cuda_guard_lnk]',
        '                            }',
        '                            incr sai_cuda_guard_hops',
        '                        }',
        '                        set sai_cuda_guard_eff_c0 $sai_cuda_guard_c0',
        '                        set sai_cuda_guard_eff_c1 $sai_cuda_guard_c1',
        '                        set sai_cuda_guard_eff_c2 $sai_cuda_guard_c2',
        '                        set sai_cuda_guard_real_tail [file tail $sai_cuda_guard_real]',
        '                        if {[regexp {^([0-9]+)\\.([0-9]+)(?:\\.([0-9]+))?(?:\\.lua)?$} $sai_cuda_guard_real_tail -> sai_cuda_guard_rc0 sai_cuda_guard_rc1 sai_cuda_guard_rc2]} {',
        '                            set sai_cuda_guard_eff_c0 $sai_cuda_guard_rc0',
        '                            set sai_cuda_guard_eff_c1 $sai_cuda_guard_rc1',
        '                            set sai_cuda_guard_eff_c2 $sai_cuda_guard_rc2',
        '                        }',
        '                        set sai_cuda_guard_v0 0; set sai_cuda_guard_v1 0; set sai_cuda_guard_v2 0',
        '                        scan $sai_cuda_guard_eff_c0 %d sai_cuda_guard_v0',
        '                        scan $sai_cuda_guard_eff_c1 %d sai_cuda_guard_v1',
        '                        if {$sai_cuda_guard_eff_c2 ne ""} {scan $sai_cuda_guard_eff_c2 %d sai_cuda_guard_v2}',
        '                        set sai_cuda_guard_norm "${sai_cuda_guard_v0}.${sai_cuda_guard_v1}.${sai_cuda_guard_v2}"',
        f'                        if {{$sai_cuda_guard_norm eq {tcl_quote(normalized_target)}}} {{continue}}',
        '                        if {![dict exists $sai_cuda_guard_reqs $sai_cuda_guard_norm]} {',
        '                            continue',
        '                        }',
        '                        set sai_cuda_guard_req [dict get $sai_cuda_guard_reqs $sai_cuda_guard_norm]',
        '                        lassign $sai_cuda_guard_req sai_cuda_guard_r0 sai_cuda_guard_r1 sai_cuda_guard_r2',
        '                        if {$sai_cuda_guard_h0 > $sai_cuda_guard_r0 || ($sai_cuda_guard_h0 == $sai_cuda_guard_r0 && ($sai_cuda_guard_h1 > $sai_cuda_guard_r1 || ($sai_cuda_guard_h1 == $sai_cuda_guard_r1 && $sai_cuda_guard_h2 >= $sai_cuda_guard_r2)))} {',
        '                            lassign $sai_cuda_guard_best_key sai_cuda_guard_b0 sai_cuda_guard_b1 sai_cuda_guard_b2',
        '                            set sai_cuda_guard_cand_is_link [expr {![catch {file type $sai_cuda_guard_cand_path} sai_cuda_guard_ct] && $sai_cuda_guard_ct eq "link"}]',
        '                            set sai_cuda_guard_better 0',
        '                            if {$sai_cuda_guard_v0 > $sai_cuda_guard_b0 || ($sai_cuda_guard_v0 == $sai_cuda_guard_b0 && ($sai_cuda_guard_v1 > $sai_cuda_guard_b1 || ($sai_cuda_guard_v1 == $sai_cuda_guard_b1 && $sai_cuda_guard_v2 > $sai_cuda_guard_b2)))} {',
        '                                set sai_cuda_guard_better 1',
        '                            } elseif {$sai_cuda_guard_v0 == $sai_cuda_guard_b0 && $sai_cuda_guard_v1 == $sai_cuda_guard_b1 && $sai_cuda_guard_v2 == $sai_cuda_guard_b2 && !$sai_cuda_guard_cand_is_link} {',
        '                                set sai_cuda_guard_better 1',
        '                            }',
        '                            if {$sai_cuda_guard_better} {',
        '                                set sai_cuda_guard_best $sai_cuda_guard_cand_ver',
        '                                set sai_cuda_guard_best_key [list $sai_cuda_guard_v0 $sai_cuda_guard_v1 $sai_cuda_guard_v2]',
        '                            }',
        '                        }',
        '                    }',
        '                }',
        '                set sai_cuda_guard_hint "Use a module compatible with $sai_cuda_guard_native on this node."',
        '                if {$sai_cuda_guard_best ne ""} {',
        '                    set sai_cuda_guard_hint "Compatible module on this node: module load ${sai_cuda_guard_family}/${sai_cuda_guard_best}"',
        '                }',
        f'                set sai_cuda_guard_msg "${{sai_cuda_guard_family}}/{cuda_version} requires NVIDIA driver >= {req_driver} for full {ptx_label} (NVRTC/JIT) support, but this node runs driver $sai_cuda_guard_driver (native max $sai_cuda_guard_native). Precompiled SASS libraries (such as cuBLAS) may appear to work while NVRTC/PTX JIT fails with CUDA_ERROR_UNSUPPORTED_PTX_VERSION.\\n$sai_cuda_guard_hint\\n{override_note}"',
        '                if {$sai_cuda_guard_policy eq "block"} {',
        '                    error $sai_cuda_guard_msg',
        '                } else {',
        '                    puts stderr "WARNING: $sai_cuda_guard_msg"',
        '                }',
        '            }',
        '        }',
        '    }',
        '    unset -nocomplain sai_cuda_guard_policy sai_cuda_guard_env_policy sai_cuda_guard_driver sai_cuda_guard_sysfs sai_cuda_guard_procfs sai_cuda_guard_fd sai_cuda_guard_raw sai_cuda_guard_match sai_cuda_guard_line sai_cuda_guard_idx sai_cuda_guard_tail sai_cuda_guard_tok sai_cuda_guard_split sai_cuda_guard_h0 sai_cuda_guard_h1 sai_cuda_guard_h2 sai_cuda_guard_ok sai_cuda_guard_compat sai_cuda_guard_native sai_cuda_guard_row sai_cuda_guard_r0 sai_cuda_guard_r1 sai_cuda_guard_r2 sai_cuda_guard_label sai_cuda_guard_family sai_cuda_guard_modname sai_cuda_guard_parent sai_cuda_guard_dir sai_cuda_guard_best sai_cuda_guard_best_key sai_cuda_guard_reqs sai_cuda_guard_entry sai_cuda_guard_c0 sai_cuda_guard_c1 sai_cuda_guard_c2 sai_cuda_guard_cand_ver sai_cuda_guard_cand_path sai_cuda_guard_real sai_cuda_guard_hops sai_cuda_guard_ftype sai_cuda_guard_lnk sai_cuda_guard_eff_c0 sai_cuda_guard_eff_c1 sai_cuda_guard_eff_c2 sai_cuda_guard_real_tail sai_cuda_guard_rc0 sai_cuda_guard_rc1 sai_cuda_guard_rc2 sai_cuda_guard_norm sai_cuda_guard_req sai_cuda_guard_v0 sai_cuda_guard_v1 sai_cuda_guard_v2 sai_cuda_guard_b0 sai_cuda_guard_b1 sai_cuda_guard_b2 sai_cuda_guard_cand_is_link sai_cuda_guard_ct sai_cuda_guard_better sai_cuda_guard_hint sai_cuda_guard_msg',
        '}',
        END_MARKER,
        '',
    ]
    return '\n'.join(lines)


def _locate_managed_block(original):
    if original is None or not original.startswith('#%Module'):
        raise ValueError('Expected an existing Tcl #%Module file.')
    lines = original.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip('\r\n') == BEGIN_MARKER]
    ends = [i for i, line in enumerate(lines) if line.rstrip('\r\n') == END_MARKER]
    if (
        original.count(BEGIN_MARKER) != len(starts)
        or original.count(END_MARKER) != len(ends)
        or len(starts) != len(ends)
        or len(starts) > 1
        or (starts and starts[0] >= ends[0])
    ):
        raise ValueError('Malformed managed CUDA driver guard block.')
    return lines, starts, ends


def apply_guard(original, block):
    """Insert or replace the managed guard block immediately after the #%Module header."""
    lines, starts, ends = _locate_managed_block(original)
    # A Tcl comment can span multiple physical lines.
    end = 1
    while True:
        line = lines[end - 1].rstrip('\r\n')
        if (len(line) - len(line.rstrip('\\'))) % 2 == 0:
            break
        if end == len(lines):
            raise ValueError('Unterminated Tcl module header continuation')
        end += 1
    header = ''.join(lines[:end])
    rest = ''.join(lines[end:])
    if starts:
        if starts[0] != end:
            raise ValueError('Managed CUDA driver guard is outside the module header')
        rest = ''.join(lines[ends[0] + 1:])
    missing_newline = not header.endswith(('\r', '\n'))
    if missing_newline or (starts and lines[end + 1] == ADDED_NEWLINE):
        block = block.replace(BEGIN_MARKER + '\n', BEGIN_MARKER + '\n' + ADDED_NEWLINE, 1)
    if missing_newline:
        header += '\n'
    elif header.endswith('\r'):
        # Some module readers only end comments at LF. Keep the original
        # separator before the body so the guard cannot change its scope.
        block = block.removesuffix('\n') + '\r'
    return header + block + rest


def remove_guard(original):
    """Remove the managed guard block, restoring the original modulefile text."""
    lines, starts, ends = _locate_managed_block(original)
    if not starts:
        return original
    header = ''.join(lines[:starts[0]])
    rest = ''.join(lines[ends[0] + 1:])
    # Older guards also marked the LF they appended to an existing CR.
    if lines[starts[0] + 1] == ADDED_NEWLINE and (not rest or header.endswith('\r\n')):
        header = header.removesuffix('\n')
    return header + rest


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def check_module_permissions(path, mode):
    if mode & 0o444 != 0o444 or mode & 0o002:
        raise ValueError(
            f'Unsafe shared modulefile permissions: {path} (mode {stat.S_IMODE(mode):04o}); '
            'must be readable by all users and not world-writable.'
        )


def read_module_target(path):
    if not path.exists() and not path.is_symlink():
        raise ValueError(f'Missing CUDA modulefile: {path}')
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ValueError(f'Broken CUDA modulefile link: {path}') from error
    info = resolved.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f'Expected a regular modulefile: {resolved}')
    check_module_permissions(resolved, info.st_mode)
    raw = resolved.read_bytes()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ValueError(f'Modulefile is not UTF-8 text: {resolved}') from error
    if not text.startswith('#%Module'):
        raise ValueError(f'Expected a Tcl #%Module file: {resolved}')
    return resolved, text, info


def _is_app_runtime_version(version):
    return (
        version in APP_RUNTIME_CUDA_VERSIONS
        or (VERSION_RE.fullmatch(version) is not None and normalize_release(version) in APP_RUNTIME_CUDA_VERSIONS)
    )


def _protected_real_paths(module_dir):
    protected = set()
    for entry in module_dir.iterdir():
        if entry.name.startswith('.') or not VERSION_RE.fullmatch(entry.name):
            continue
        if _is_app_runtime_version(entry.name):
            try:
                protected.add(entry.resolve(strict=True))
            except OSError:
                continue
    return protected


def _canonical_group_identity(resolved, group_entries):
    """Choose the canonical version and entry path for a deduplicated real file."""
    regular_entries = [(ver, path) for ver, path in group_entries if not path.is_symlink()]
    if len(regular_entries) == 1:
        return regular_entries[0]
    if VERSION_RE.fullmatch(resolved.name):
        for ver, path in group_entries:
            if ver == resolved.name:
                return ver, path
        return resolved.name, group_entries[0][1]
    if len(group_entries) == 1:
        return group_entries[0]
    names = ', '.join(ver for ver, _ in group_entries)
    raise ValueError(f'Multiple CUDA versions point to the same modulefile: {names} -> {resolved}')


def discover_targets(
    module_dir,
    *,
    removing=False,
    versions=None,
    policy=None,
    include_app_runtime=False,
    min_driver=None,
    ptx_version=None,
    compat_dir=None,
    driver_version_files=DEFAULT_DRIVER_VERSION_FILES,
):
    """Resolve targeted CUDA modulefiles and their desired guard blocks."""
    module_dir = Path(module_dir)
    if not module_dir.is_dir():
        raise ValueError(f'CUDA module directory does not exist: {module_dir}')
    if (min_driver is not None or ptx_version is not None or compat_dir is not None) and (
        not versions or len(versions) != 1
    ):
        raise ValueError('--min-driver, --ptx-version, and --compat-dir require exactly one --version.')

    module_dir_real = module_dir.resolve()
    protected_real = _protected_real_paths(module_dir)
    explicit = list(dict.fromkeys(versions)) if versions else None
    targets = []
    deferred = []

    if explicit is None:
        grouped = {}
        order = []
        for entry in sorted(module_dir.iterdir(), key=lambda item: item.name):
            if entry.name.startswith('.') or not VERSION_RE.fullmatch(entry.name):
                continue
            ver = entry.name
            parse_version(ver, label='CUDA version')
            resolved, original, info = read_module_target(entry)
            if resolved not in grouped:
                grouped[resolved] = {
                    'original': original,
                    'stat': info,
                    'entries': [],
                }
                order.append(resolved)
            grouped[resolved]['entries'].append((ver, entry))

        for resolved in order:
            record = grouped[resolved]
            entries = record['entries']
            is_protected = (
                resolved in protected_real
                or _is_app_runtime_version(resolved.name)
                or any(_is_app_runtime_version(ver) for ver, _ in entries)
            )
            if is_protected and not include_app_runtime:
                prot_entries = [(ver, path) for ver, path in entries if _is_app_runtime_version(ver)]
                if prot_entries:
                    canonical_ver, canonical_entry = prot_entries[0]
                elif VERSION_RE.fullmatch(resolved.name):
                    canonical_ver, canonical_entry = resolved.name, entries[0][1]
                else:
                    canonical_ver, canonical_entry = entries[0]
                aliases = [ver for ver, _ in entries if ver != canonical_ver]
                alias_note = f' (aliases: {", ".join(aliases)})' if aliases else ''
                opt_in = (
                    f'--version {canonical_entry.name} --include-app-runtime'
                    if canonical_entry.name != canonical_ver
                    else f'--version {canonical_ver}'
                )
                deferred.append((
                    canonical_ver,
                    canonical_entry,
                    f'protected application runtime dependency{alias_note}; '
                    f'pass {opt_in} to guard with warn policy',
                ))
                continue
            canonical_ver, canonical_entry = _canonical_group_identity(resolved, entries)
            aliases = [ver for ver, _ in entries if ver != canonical_ver]
            effective_policy = (
                policy
                if policy is not None
                else ('warn' if is_protected else 'block')
            )
            block = None if removing else render_guard_block(
                canonical_ver,
                policy=effective_policy,
                min_driver=min_driver,
                ptx_version=ptx_version,
                compat_dir=compat_dir,
                driver_version_files=driver_version_files,
            )
            targets.append({
                'entry_name': canonical_entry.name,
                'version': canonical_ver,
                'entry_path': canonical_entry,
                'resolved_path': resolved,
                'aliases': tuple(aliases),
                'policy': effective_policy,
                'original': record['original'],
                'updated': None if removing else apply_guard(record['original'], block),
                'removed': remove_guard(record['original']),
                'stat': record['stat'],
            })
    else:
        seen_real = {}
        for ver in explicit:
            parse_version(ver, label='CUDA version')
            entry_path = module_dir / ver
            resolved, original, info = read_module_target(entry_path)
            if resolved in seen_real:
                raise ValueError(
                    f'Multiple CUDA versions point to the same modulefile: {seen_real[resolved]} and {ver} -> {resolved}'
                )
            seen_real[resolved] = ver
            is_protected = (
                resolved in protected_real
                or _is_app_runtime_version(ver)
                or _is_app_runtime_version(resolved.name)
            )
            if entry_path.is_symlink():
                if is_protected and not _is_app_runtime_version(ver) and not include_app_runtime:
                    raise ValueError(
                        f'Refusing to overwrite protected CUDA modulefile {resolved} through alias '
                        f'cuda/{ver}; target the canonical version explicitly or pass --include-app-runtime.'
                    )
                if (
                    resolved.parent == module_dir_real
                    and VERSION_RE.fullmatch(resolved.name)
                    and resolved.name != ver
                ):
                    raise ValueError(
                        f'Refusing to stamp cuda/{ver} guard onto symlink target cuda/{resolved.name}; '
                        f'pass --version {resolved.name} instead.'
                    )
            # Determine the driver threshold from the resolved real target file when a public
            # cross-directory alias (e.g. cuda/12.2 -> /other/12.2.1) points to an exact version.
            effective_ver = (
                resolved.name
                if (entry_path.is_symlink() and VERSION_RE.fullmatch(resolved.name))
                else ver
            )
            effective_policy = (
                policy
                if policy is not None
                else ('warn' if is_protected else 'block')
            )
            block = None if removing else render_guard_block(
                effective_ver,
                policy=effective_policy,
                min_driver=min_driver,
                ptx_version=ptx_version,
                compat_dir=compat_dir,
                driver_version_files=driver_version_files,
            )
            targets.append({
                'entry_name': ver,
                'version': effective_ver,
                'entry_path': entry_path,
                'resolved_path': resolved,
                'aliases': (ver,) if ver != effective_ver else (),
                'policy': effective_policy,
                'original': original,
                'updated': None if removing else apply_guard(original, block),
                'removed': remove_guard(original),
                'stat': info,
            })

    if not targets:
        raise ValueError(f'No eligible CUDA Tcl modulefiles found in {module_dir}.')
    return targets, deferred


@contextmanager
def locked_module(target):
    # Linux NFS needs a writable regular file for an exclusive flock.
    descriptor = os.open(target, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        if not os.path.samestat(os.fstat(descriptor), target.stat()):
            raise ValueError(f'Modulefile replaced while waiting for lock: {target}')
        yield
    finally:
        os.close(descriptor)


def atomic_write_preserving_meta(target, content, info):
    data = content.encode('utf-8')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb',
            dir=target.parent,
            prefix=f'.{target.name}.cuda-guard-',
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), info.st_uid, info.st_gid)
            else:
                current_gid = os.fstat(stream.fileno()).st_gid
                if current_gid != info.st_gid:
                    try:
                        os.fchown(stream.fileno(), -1, info.st_gid)
                    except PermissionError as error:
                        raise PermissionError(
                            f'Cannot preserve group ownership (gid {info.st_gid}) on {target} as non-root; '
                            'run as a member of that group or as root.'
                        ) from error
            os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        dir_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _validate_backup_dir(backup_dir, module_dir, target_paths):
    if backup_dir.is_symlink():
        raise ValueError(f'Refusing symlink backup directory: {backup_dir}')
    resolved_backup = backup_dir.resolve()
    forbidden_roots = [Path(module_dir).resolve()]
    for target in target_paths:
        parent = Path(target).resolve().parent
        if parent not in forbidden_roots:
            forbidden_roots.append(parent)
    for root in forbidden_roots:
        if resolved_backup == root or resolved_backup.is_relative_to(root):
            raise ValueError(
                f'Refusing backup directory inside module directory: {backup_dir} (module root {root})'
            )
    return resolved_backup


def backup_original(backup_dir, module_dir, target_entry, original_bytes):
    _validate_backup_dir(backup_dir, module_dir, [target_entry['resolved_path']])
    backup_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    name = f'{target_entry["version"]}.{checksum(original_bytes)[:16]}.bak'
    saved = backup_dir / name
    if os.path.lexists(saved):
        if saved.is_symlink() or not saved.is_file() or saved.read_bytes() != original_bytes:
            raise ValueError(f'Conflicting backup file already exists: {saved}')
        return saved
    with saved.open('xb') as stream:
        stream.write(original_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    return saved


def run_action(
    mode,
    *,
    module_dir=DEFAULT_MODULE_DIR,
    versions=None,
    policy=None,
    include_app_runtime=False,
    min_driver=None,
    ptx_version=None,
    compat_dir=None,
    backup_dir=None,
    driver_version_files=DEFAULT_DRIVER_VERSION_FILES,
):
    targets, deferred = discover_targets(
        module_dir,
        removing=mode == 'remove',
        versions=versions,
        policy=policy,
        include_app_runtime=include_app_runtime,
        min_driver=min_driver,
        ptx_version=ptx_version,
        compat_dir=compat_dir,
        driver_version_files=driver_version_files,
    )
    for ver, path, reason in deferred:
        print(f'deferred: cuda/{ver} ({path}): {reason}')

    if mode == 'check':
        for item in targets:
            state = 'already current' if item['original'] == item['updated'] else f'guard ready (policy={item["policy"]})'
            print(f'cuda/{item["version"]} ({item["resolved_path"]}): {state}')
        print('check: CUDA driver guard preflight OK')
        return targets

    if mode == 'verify':
        mismatches = []
        for item in targets:
            if item['original'] != item['updated']:
                mismatches.append(f'cuda/{item["version"]} ({item["resolved_path"]})')
        if mismatches:
            raise ValueError('CUDA driver guard differs or missing: ' + ', '.join(mismatches))
        for item in targets:
            print(f'cuda/{item["version"]} ({item["resolved_path"]}): verified (policy={item["policy"]})')
        print('verify: CUDA driver guard configuration OK')
        return targets

    desired_key = 'updated' if mode == 'install' else 'removed'
    resolved_backup_dir = (
        Path(backup_dir)
        if backup_dir is not None
        else Path.home() / 'sai-hpc-module-backups' / 'cuda-driver-guard' / (
            datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + str(os.getpid())
        )
    )
    _validate_backup_dir(resolved_backup_dir, module_dir, [item['resolved_path'] for item in targets])

    changed = 0
    for item in targets:
        target = item['resolved_path']
        with locked_module(target):
            rechecked, current, info = read_module_target(item['entry_path'])
            if rechecked != target:
                raise ValueError(f'Modulefile symlink changed during {mode}: {item["entry_path"]}')
            if current != item['original']:
                raise ValueError(f'Modulefile changed during {mode}: {target}')
            desired = item[desired_key]
            if current == desired:
                print(f'cuda/{item["version"]} ({target}): already unchanged')
                continue
            if os.geteuid() not in (0, info.st_uid):
                raise PermissionError(f'Cannot preserve modulefile owner on {target}')
            saved = backup_original(resolved_backup_dir, Path(module_dir), item, current.encode('utf-8'))
            atomic_write_preserving_meta(target, desired, info)
            changed += 1
            print(
                f'{mode}: cuda/{item["version"]} ({target}) '
                f'sha256={checksum(desired.encode("utf-8"))[:16]} backup={saved}'
            )
    if mode == 'install':
        run_action(
            'verify',
            module_dir=module_dir,
            versions=[item['entry_name'] for item in targets],
            policy=policy,
            include_app_runtime=True,
            min_driver=min_driver,
            ptx_version=ptx_version,
            compat_dir=compat_dir,
            driver_version_files=driver_version_files,
        )
    print(f'{mode}: updated {changed} CUDA modulefile(s)')
    return targets


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for mode in ('check', 'install', 'verify', 'remove'):
        modes.add_argument('--' + mode, dest='mode', action='store_const', const=mode)
    parser.set_defaults(mode='check')
    parser.add_argument('--module-dir', type=Path, default=DEFAULT_MODULE_DIR)
    parser.add_argument(
        '--version',
        dest='versions',
        action='append',
        help='Exact CUDA module version to manage (repeatable); defaults to auto-discovery.',
    )
    parser.add_argument(
        '--policy',
        choices=VALID_POLICIES,
        default=None,
        help='Override default guard policy (block or warn).',
    )
    parser.add_argument(
        '--include-app-runtime',
        action='store_true',
        help='Also include protected app-runtime CUDA modules (e.g. 12.9.1) during auto-discovery.',
    )
    parser.add_argument('--min-driver', help='Explicit minimum Linux driver version (single --version only).')
    parser.add_argument('--ptx-version', help='Explicit PTX ISA version label (single --version only).')
    parser.add_argument('--compat-dir', help='Explicit verified NVIDIA forward-compat directory (single --version only).')
    parser.add_argument('--backup-dir', type=Path, help='Directory outside the module directory for backups.')
    args = parser.parse_args(argv)
    try:
        run_action(
            args.mode,
            module_dir=args.module_dir,
            versions=args.versions,
            policy=args.policy,
            include_app_runtime=args.include_app_runtime,
            min_driver=args.min_driver,
            ptx_version=args.ptx_version,
            compat_dir=args.compat_dir,
            backup_dir=args.backup_dir,
        )
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
