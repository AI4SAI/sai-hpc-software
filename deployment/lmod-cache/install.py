#!/usr/bin/env python3
"""Install, verify, or remove the restricted shared Lmod cache refresher on login hosts.

Installs:
- /usr/local/libexec/sai-lmod-cache-refresh (root:root 0755, immutable Python helper)
- /usr/local/bin/sai-refresh-lmod-cache (root:root 0755, strict user entrypoint)
- /etc/sudoers.d/20-sai-lmod-cache-refresh (root:root 0440, validated via visudo -cf)
- Optional: /etc/sai-lmod-cache-refresh.json (root:root 0644, private site path overrides)
- Optional: /etc/systemd/system/sai-lmod-cache-refresh.service (manual oneshot unit)
"""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

PACKAGE = Path(__file__).resolve().parent
SOURCE_HELPER = PACKAGE / 'refresh.py'
HELPER_REL = Path('usr/local/libexec/sai-lmod-cache-refresh')
WRAPPER_REL = Path('usr/local/bin/sai-refresh-lmod-cache')
SUDOERS_REL = Path('etc/sudoers.d/20-sai-lmod-cache-refresh')
SYSTEMD_REL = Path('etc/systemd/system/sai-lmod-cache-refresh.service')
SITE_CONFIG_REL = Path('etc/sai-lmod-cache-refresh.json')

MANAGED_HEADER = '# Managed by sai-hpc-software deployment/lmod-cache/install.py'
DEFAULT_VISUDO_CANDIDATES = ('/usr/sbin/visudo', '/sbin/visudo', 'visudo')

PRINCIPAL_RE = re.compile(r'^%?[a-z_][a-z0-9_.-]{0,63}$')
USERNAME_RE = re.compile(r'^[a-z_][a-z0-9_.-]{0,63}$')
FORBIDDEN_PRINCIPALS = frozenset((
    'ALL', 'root', '%root', '%sudo', '%wheel', '%adm', '%admin', '%staff',
))
FORBIDDEN_RUNAS = frozenset(('root', 'ALL'))


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def validate_principal(value):
    if not isinstance(value, str):
        raise ValueError(f'Invalid sudoers principal: {value!r}')
    name = value.strip()
    if not name or name in FORBIDDEN_PRINCIPALS or not PRINCIPAL_RE.fullmatch(name):
        raise ValueError(
            f'Unsafe or invalid sudoers principal {value!r}: must be a specific non-root '
            'Unix/directory user or %group (for example maintainer1 or %lmod-maintainers).'
        )
    return name


def validate_runas_user(value):
    if not isinstance(value, str):
        raise ValueError(f'Invalid runas user: {value!r}')
    name = value.strip()
    if not name or name in FORBIDDEN_RUNAS or not USERNAME_RE.fullmatch(name):
        raise ValueError(
            f'Invalid runas user {value!r}: must be a specific non-root cache-owner account '
            '(root is rejected because NFS root_squash blocks root writes).'
        )
    return name


def _validate_clean_abs_path(value, *, label):
    if not isinstance(value, str) or not value.startswith('/') or value.startswith('//') or '\0' in value:
        raise ValueError(f'Invalid absolute path for {label}: {value!r}')
    if '..' in Path(value).parts:
        raise ValueError(f'Path traversal is forbidden for {label}: {value!r}')
    return value


def render_site_config(site_overrides):
    if not site_overrides:
        return None
    normalized = {}
    for key in ('cache_dir', 'modulespath_file', 'allowed_lmod_root'):
        if site_overrides.get(key) is not None:
            normalized[key] = _validate_clean_abs_path(str(site_overrides[key]), label=key)
    for key in ('module_roots', 'cache_tool_candidates'):
        values = site_overrides.get(key)
        if values:
            normalized[key] = [_validate_clean_abs_path(str(item), label=key) for item in values]
    if not normalized:
        return None
    return json.dumps(normalized, indent=2, sort_keys=True) + '\n'


def render_wrapper(*, runas_user, helper_path='/' + str(HELPER_REL), sudo_bin='/usr/bin/sudo'):
    runas = validate_runas_user(runas_user)
    return (
        '#!/usr/bin/bash\n'
        f'{MANAGED_HEADER}\n'
        'set -euo pipefail\n'
        'if [[ $# -eq 0 ]]; then\n'
        '    action=--check\n'
        'elif [[ $# -eq 1 && ( "$1" == "--check" || "$1" == "--refresh" ) ]]; then\n'
        '    action="$1"\n'
        'else\n'
        '    printf "Usage: sai-refresh-lmod-cache [--check|--refresh]\\n" >&2\n'
        '    exit 2\n'
        'fi\n'
        f'if [[ "$(/usr/bin/id -un)" == "{runas}" ]]; then\n'
        f'    exec "{helper_path}" "$action"\n'
        'fi\n'
        f'exec "{sudo_bin}" -n -u "{runas}" -- "{helper_path}" "$action"\n'
    )


def render_sudoers(principals, *, runas_user, helper_path='/' + str(HELPER_REL)):
    runas = validate_runas_user(runas_user)
    if not principals:
        raise ValueError('At least one --principal (user or %group) is required.')
    cleaned = list(dict.fromkeys(validate_principal(p) for p in principals))
    who = ', '.join(cleaned)
    return (
        f'{MANAGED_HEADER}\n'
        '# Restricted shared Lmod spider cache refresh (no arbitrary paths, args, or env).\n'
        f'Defaults!{helper_path} env_reset, !setenv, !env_keep, '
        'secure_path="/usr/sbin:/usr/bin:/sbin:/bin", umask=0022, use_pty\n'
        f'{who} ALL=({runas}) NOPASSWD: {helper_path} --check, {helper_path} --refresh\n'
    )


def render_systemd_unit(*, runas_user, runas_group=None, helper_path='/' + str(HELPER_REL)):
    runas = validate_runas_user(runas_user)
    group = validate_runas_user(runas_group) if runas_group is not None else runas
    return (
        f'{MANAGED_HEADER}\n'
        '[Unit]\n'
        'Description=Refresh shared Lmod spider cache\n'
        'After=network-online.target remote-fs.target\n'
        '\n'
        '[Service]\n'
        'Type=oneshot\n'
        f'User={runas}\n'
        f'Group={group}\n'
        f'ExecStart={helper_path} --refresh\n'
        'UMask=0022\n'
        'NoNewPrivileges=yes\n'
        'PrivateTmp=yes\n'
        'ProtectSystem=full\n'
        'ProtectHome=yes\n'
        'ProtectKernelTunables=yes\n'
        'ProtectKernelModules=yes\n'
        'ProtectControlGroups=yes\n'
    )


def find_visudo(explicit=None):
    if explicit is not None:
        return str(explicit)
    for candidate in DEFAULT_VISUDO_CANDIDATES:
        found = shutil.which(candidate)
        if found:
            return found
    raise RuntimeError('visudo not found; install sudo or pass --visudo explicitly')


def validate_sudoers_text(text, *, visudo_bin=None):
    visudo = find_visudo(visudo_bin)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='sai-lmod-sudoers-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
        os.chmod(temporary, 0o440)
        result = subprocess.run([visudo, '-cf', str(temporary)], text=True, capture_output=True)
        if result.returncode != 0:
            raise ValueError(f'visudo validation failed: {(result.stderr or result.stdout).strip()}')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def desired_artifacts(
    principals,
    *,
    runas_user,
    with_systemd=False,
    site_overrides=None,
    root=Path('/'),
):
    root = Path(root)
    helper_bytes = SOURCE_HELPER.read_bytes()
    if not helper_bytes.startswith(b'#!/usr/bin/python3 -IB\n'):
        raise ValueError(f'Unexpected shebang in source helper: {SOURCE_HELPER}')
    sudoers_text = render_sudoers(principals, runas_user=runas_user)
    wrapper_text = render_wrapper(runas_user=runas_user)
    items = [
        (root / HELPER_REL, helper_bytes, 0o755),
        (root / WRAPPER_REL, wrapper_text.encode('utf-8'), 0o755),
        (root / SUDOERS_REL, sudoers_text.encode('utf-8'), 0o440),
    ]
    site_config_text = render_site_config(site_overrides)
    if site_config_text is not None:
        items.append((root / SITE_CONFIG_REL, site_config_text.encode('utf-8'), 0o644))
    if with_systemd:
        unit_text = render_systemd_unit(runas_user=runas_user)
        items.append((root / SYSTEMD_REL, unit_text.encode('utf-8'), 0o644))
    return items, sudoers_text


def _validate_existing_dir_security(directory, *, require_root):
    if directory.is_symlink():
        raise ValueError(f'Refusing symlink parent directory: {directory}')
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f'Parent path is not a directory: {directory}')
    if info.st_mode & 0o022:
        raise ValueError(
            f'Unsafe group/world-writable parent directory: {directory} '
            f'(mode {stat.S_IMODE(info.st_mode):04o}; must not be writable by group or others)'
        )
    if require_root and info.st_uid != 0:
        raise ValueError(
            f'Unsafe non-root-owned parent directory: {directory} (uid {info.st_uid} != 0)'
        )


def _ensure_safe_parent(root, path, *, create=False):
    require_root = os.geteuid() == 0
    _validate_existing_dir_security(root, require_root=require_root)
    rel_parts = path.parent.relative_to(root).parts
    current = root
    for part in rel_parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f'Refusing symlink parent directory: {current}')
        if current.exists():
            _validate_existing_dir_security(current, require_root=require_root)
        elif create:
            current.mkdir(mode=0o755)
            if require_root:
                os.chown(current, 0, 0)
            current.chmod(0o755)


def _owner_matches(info):
    if os.geteuid() != 0:
        return True
    return info.st_uid == 0 and info.st_gid == 0


def _atomic_write(root, target, data, mode):
    _ensure_safe_parent(root, target, create=True)
    if target.is_symlink():
        raise ValueError(f'Refusing to overwrite symlink destination: {target}')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb',
            dir=target.parent,
            prefix=f'.{target.name}.sai-lmod-',
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), 0, 0)
            os.fchmod(stream.fileno(), mode)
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


def _backup_existing(backup_dir, root, target):
    if not target.exists():
        return None
    if backup_dir.is_symlink():
        raise ValueError(f'Refusing symlink backup directory: {backup_dir}')
    backup_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    raw = target.read_bytes()
    rel = str(target.relative_to(root)).replace('/', '__')
    saved = backup_dir / f'{rel}.{sha256_bytes(raw)[:16]}.bak'
    if os.path.lexists(saved):
        if saved.is_symlink() or not saved.is_file() or saved.read_bytes() != raw:
            raise ValueError(f'Conflicting backup file already exists: {saved}')
        return saved
    with saved.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return saved


def _is_managed_systemd_unit(path):
    text = path.read_text(encoding='utf-8', errors='replace')
    return MANAGED_HEADER in text.splitlines()[:5]


def run_action(
    mode,
    *,
    principals=None,
    runas_user=None,
    with_systemd=False,
    site_overrides=None,
    root=Path('/'),
    backup_dir=None,
    visudo_bin=None,
):
    root = Path(root).resolve()

    if mode == 'remove':
        resolved_backup = (
            Path(backup_dir)
            if backup_dir is not None
            else Path.home() / 'sai-lmod-cache-installer-backups' / (
                datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + str(os.getpid())
            )
        )
        # Always revoke sudoers first, clean up any managed systemd unit or site config
        # regardless of whether --with-systemd was passed, and never require --principal or visudo.
        removal_order = (
            (root / SUDOERS_REL, False),
            (root / SYSTEMD_REL, True),
            (root / SITE_CONFIG_REL, False),
            (root / WRAPPER_REL, False),
            (root / HELPER_REL, False),
        )
        removed_paths = []
        removed_systemd = False
        for target, require_managed_header in removal_order:
            if target.is_symlink():
                raise ValueError(f'Refusing to remove symlink: {target}')
            if not target.exists():
                print(f'absent: {target}')
                continue
            if not target.is_file():
                raise ValueError(f'Refusing to remove non-regular path: {target}')
            if require_managed_header and not _is_managed_systemd_unit(target):
                raise ValueError(f'Refusing to remove unmanaged systemd unit: {target}')
            saved = _backup_existing(resolved_backup, root, target)
            target.unlink()
            removed_paths.append(target)
            if target == root / SYSTEMD_REL:
                removed_systemd = True
            print(f'removed: {target}' + (f' backup={saved}' if saved else ''))
        if removed_systemd:
            print('note: removed systemd unit; run "systemctl daemon-reload" on the target host')
        print('remove: restricted Lmod cache refresh files removed')
        return removed_paths

    if not principals:
        raise ValueError('At least one --principal (user or %group) is required for --' + mode + '.')
    if not runas_user:
        raise ValueError('--runas-user (non-root cache owner account) is required for --' + mode + '.')

    items, sudoers_text = desired_artifacts(
        principals,
        runas_user=runas_user,
        with_systemd=with_systemd,
        site_overrides=site_overrides,
        root=root,
    )
    validate_sudoers_text(sudoers_text, visudo_bin=visudo_bin)

    if mode == 'check':
        for target, data, expected_mode in items:
            _ensure_safe_parent(root, target, create=False)
            if target.is_symlink():
                raise ValueError(f'Destination is a symlink: {target}')
            if not target.exists():
                state = f'missing (will install mode {expected_mode:04o})'
            else:
                info = target.stat()
                if (
                    target.read_bytes() == data
                    and stat.S_IMODE(info.st_mode) == expected_mode
                    and _owner_matches(info)
                ):
                    state = 'already current'
                else:
                    state = f'update ready (mode {expected_mode:04o})'
            print(f'{target}: {state}')
        print('check: restricted Lmod cache refresh configuration OK (visudo validated)')
        return items

    if mode == 'verify':
        mismatches = []
        for target, data, expected_mode in items:
            try:
                _ensure_safe_parent(root, target, create=False)
            except ValueError as error:
                mismatches.append(str(error))
                continue
            if target.is_symlink() or not target.is_file():
                mismatches.append(f'missing/non-regular: {target}')
                continue
            info = target.stat()
            if stat.S_IMODE(info.st_mode) != expected_mode:
                mismatches.append(f'mode mismatch on {target}: {stat.S_IMODE(info.st_mode):04o} != {expected_mode:04o}')
            if not _owner_matches(info):
                mismatches.append(f'ownership mismatch on {target}: {info.st_uid}:{info.st_gid} != 0:0')
            if target.read_bytes() != data:
                mismatches.append(f'content mismatch on {target}')
        if mismatches:
            raise ValueError('Verification failed: ' + '; '.join(mismatches))
        for target, data, expected_mode in items:
            print(f'verified: {target} mode={expected_mode:04o} sha256={sha256_bytes(data)[:16]}')
        print('verify: restricted Lmod cache refresh installation OK')
        return items

    resolved_backup = (
        Path(backup_dir)
        if backup_dir is not None
        else Path.home() / 'sai-lmod-cache-installer-backups' / (
            datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + str(os.getpid())
        )
    )

    if mode == 'install':
        for target, data, expected_mode in items:
            _ensure_safe_parent(root, target, create=False)
            if target.is_symlink():
                raise ValueError(f'Refusing symlink destination: {target}')
            if target.exists():
                info = target.stat()
                if (
                    target.read_bytes() == data
                    and stat.S_IMODE(info.st_mode) == expected_mode
                    and _owner_matches(info)
                ):
                    print(f'unchanged: {target}')
                    continue
            saved = _backup_existing(resolved_backup, root, target)
            _atomic_write(root, target, data, expected_mode)
            print(
                f'installed: {target} mode={expected_mode:04o} sha256={sha256_bytes(data)[:16]}'
                + (f' backup={saved}' if saved else '')
            )
        run_action(
            'verify',
            principals=principals,
            runas_user=runas_user,
            with_systemd=with_systemd,
            site_overrides=site_overrides,
            root=root,
            visudo_bin=visudo_bin,
        )
        return items

    raise ValueError(f'Unsupported mode: {mode}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for mode in ('check', 'install', 'verify', 'remove'):
        modes.add_argument('--' + mode, dest='mode', action='store_const', const=mode)
    parser.set_defaults(mode='check')
    parser.add_argument(
        '--principal',
        dest='principals',
        action='append',
        help='Authorized non-root user or %%group (repeatable; required for --check/--install/--verify).',
    )
    parser.add_argument(
        '--runas-user',
        help='Non-root cache-owner account for sudo Runas (required for --check/--install/--verify).',
    )
    parser.add_argument(
        '--with-systemd',
        action='store_true',
        help='Also install optional manual oneshot unit /etc/systemd/system/sai-lmod-cache-refresh.service.',
    )
    parser.add_argument('--cache-dir', help='Optional private site override for shared Lmod cache directory.')
    parser.add_argument('--modulespath-file', help='Optional private site override for Lmod .modulespath file.')
    parser.add_argument('--lmod-root', help='Optional private site override for trusted Lmod installation root.')
    parser.add_argument(
        '--module-root',
        dest='module_roots',
        action='append',
        help='Optional private site override for ordered public module roots (repeatable).',
    )
    parser.add_argument(
        '--cache-tool',
        dest='cache_tool_candidates',
        action='append',
        help='Optional private site override for update_lmod_system_cache_files path (repeatable).',
    )
    parser.add_argument(
        '--root',
        type=Path,
        default=Path('/'),
        help='Target filesystem root (default: /; override for offline staging/testing).',
    )
    parser.add_argument('--backup-dir', type=Path, help='Backup directory for replaced/removed files.')
    parser.add_argument('--visudo', help='Path to visudo binary (defaults to /usr/sbin/visudo).')
    args = parser.parse_args(argv)
    site_overrides = {
        'cache_dir': args.cache_dir,
        'modulespath_file': args.modulespath_file,
        'allowed_lmod_root': args.lmod_root,
        'module_roots': args.module_roots,
        'cache_tool_candidates': args.cache_tool_candidates,
    }
    if not any(site_overrides.values()):
        site_overrides = None
    try:
        run_action(
            args.mode,
            principals=args.principals,
            runas_user=args.runas_user,
            with_systemd=args.with_systemd,
            site_overrides=site_overrides,
            root=args.root,
            backup_dir=args.backup_dir,
            visudo_bin=args.visudo,
        )
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
