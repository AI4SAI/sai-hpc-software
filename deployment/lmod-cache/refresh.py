#!/usr/bin/python3 -IB
"""Serialized refresher with per-file atomic replacement for a shared Lmod spider cache.

Intended to be installed root-owned (0755) at /usr/local/libexec/sai-lmod-cache-refresh
and invoked by authorized software maintainers as the non-root cache owner (for example
``sudo -n -u <cache_owner> /usr/local/libexec/sai-lmod-cache-refresh --refresh``).

Production CLI invocations accept ONLY ``--check`` or ``--refresh`` and never read
caller environment variables or path arguments. Optional site-specific paths may be
supplied via a root-owned private configuration file at /etc/sai-lmod-cache-refresh.json.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid

SITE_CONFIG_PATH = Path('/etc/sai-lmod-cache-refresh.json')
CACHE_DIR = Path('/opt/modules/lmod/cache')
MODULESPATH_FILE = Path('/etc/lmod/.modulespath')
MODULE_ROOTS = (
    Path('/opt/modules/modulefiles/apps'),
    Path('/opt/modules/modulefiles/devtools'),
    Path('/opt/modules/modulefiles/compiler'),
    Path('/opt/modules/modulefiles/mathlib'),
    Path('/opt/modules/modulefiles/mpi'),
)
ALLOWED_LMOD_ROOT = Path('/opt/modules/lmod')
CACHE_TOOL_CANDIDATES = (
    Path('/opt/modules/lmod/lmod/libexec/update_lmod_system_cache_files'),
)
LOCK_FILENAME = '.refresh.lock'
TIMESTAMP_FILENAME = 'system.txt'
OLD_TIMESTAMP_FILENAME = 'system.old.txt'
STAGE_PREFIX = '.refresh-stage-'
BACKUP_DIR_NAME = '.sai-lmod-cache-backups'
BACKUP_POINTER_NAME = 'current'
BACKUP_IN_PROGRESS_NAME = '.publish-in-progress'
BACKUP_GEN_PREFIX = 'gen-'
BACKUP_GEN_RE = re.compile(r'^gen-[0-9a-f]{32}$')
BACKUP_MANIFEST_NAME = 'manifest.json'
DEFAULT_LOCK_TIMEOUT = 60.0
DEFAULT_TOOL_TIMEOUT = 300.0
FIXED_PATH = '/usr/sbin:/usr/bin:/sbin:/bin'


@dataclass(frozen=True)
class RefreshConfig:
    cache_dir: Path = CACHE_DIR
    modulespath_file: Path = MODULESPATH_FILE
    module_roots: tuple = MODULE_ROOTS
    allowed_lmod_root: Path = ALLOWED_LMOD_ROOT
    cache_tool_candidates: tuple = CACHE_TOOL_CANDIDATES
    lock_timeout: float = DEFAULT_LOCK_TIMEOUT
    tool_timeout: float = DEFAULT_TOOL_TIMEOUT


def _require_clean_abs_path(value, *, label):
    if not isinstance(value, str) or not value.startswith('/') or value.startswith('//') or '\0' in value:
        raise ValueError(f'Invalid absolute path for {label}: {value!r}')
    path = Path(value)
    if '..' in path.parts:
        raise ValueError(f'Path traversal is forbidden for {label}: {value!r}')
    return path


def load_site_config(config_path=SITE_CONFIG_PATH, *, require_root_owner=True):
    """Load optional private site overrides from a root-owned non-writable JSON file."""
    path = Path(config_path)
    if not os.path.lexists(path):
        return RefreshConfig()
    if path.is_symlink():
        raise ValueError(f'Refusing symlink site configuration file: {path}')
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f'Site configuration is not a regular file: {path}')
    if info.st_mode & 0o022:
        raise ValueError(
            f'Unsafe group/world-writable site configuration file: {path} (mode {stat.S_IMODE(info.st_mode):04o})'
        )
    if require_root_owner and info.st_uid != 0:
        raise ValueError(f'Site configuration must be owned by root: {path} (uid {info.st_uid})')
    parent_info = path.parent.stat()
    if path.parent.is_symlink() or (parent_info.st_mode & 0o022):
        raise ValueError(f'Unsafe parent directory for site configuration: {path.parent}')
    if require_root_owner and parent_info.st_uid != 0:
        raise ValueError(f'Site configuration parent directory must be owned by root: {path.parent}')

    raw = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(raw, dict):
        raise ValueError(f'Site configuration must be a JSON object: {path}')
    allowed_keys = {
        'cache_dir',
        'modulespath_file',
        'module_roots',
        'allowed_lmod_root',
        'cache_tool_candidates',
        'lock_timeout',
        'tool_timeout',
    }
    unknown = set(raw) - allowed_keys
    if unknown:
        raise ValueError(f'Unknown key(s) in site configuration {path}: {", ".join(sorted(unknown))}')

    kwargs = {}
    if 'cache_dir' in raw:
        kwargs['cache_dir'] = _require_clean_abs_path(raw['cache_dir'], label='cache_dir')
    if 'modulespath_file' in raw:
        kwargs['modulespath_file'] = _require_clean_abs_path(raw['modulespath_file'], label='modulespath_file')
    if 'allowed_lmod_root' in raw:
        kwargs['allowed_lmod_root'] = _require_clean_abs_path(raw['allowed_lmod_root'], label='allowed_lmod_root')
    if 'module_roots' in raw:
        roots = raw['module_roots']
        if not isinstance(roots, list) or not roots:
            raise ValueError('module_roots in site configuration must be a non-empty list')
        kwargs['module_roots'] = tuple(_require_clean_abs_path(item, label='module_roots') for item in roots)
    if 'cache_tool_candidates' in raw:
        tools = raw['cache_tool_candidates']
        if not isinstance(tools, list) or not tools:
            raise ValueError('cache_tool_candidates in site configuration must be a non-empty list')
        kwargs['cache_tool_candidates'] = tuple(
            _require_clean_abs_path(item, label='cache_tool_candidates') for item in tools
        )
    if 'lock_timeout' in raw:
        kwargs['lock_timeout'] = float(raw['lock_timeout'])
    if 'tool_timeout' in raw:
        kwargs['tool_timeout'] = float(raw['tool_timeout'])
    return RefreshConfig(**kwargs)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def current_username():
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return str(os.geteuid())


def owner_label(uid, gid):
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = str(uid)
    return f'{user}({uid}):{gid}'


def verify_modulespath(modulespath_file, expected_roots):
    """Ensure the Lmod modulespath file matches the exact ordered public module roots."""
    path = Path(modulespath_file)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Missing or non-regular Lmod modulespath file: {path}')
    entries = []
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.split('#', 1)[0].strip()
        if line:
            entries.append(Path(line))
    expected = [Path(root) for root in expected_roots]
    if entries != expected:
        raise ValueError(
            f'Lmod modulespath drift in {path}: found {[str(p) for p in entries]}, '
            f'expected {[str(p) for p in expected]}'
        )
    return entries


def resolve_cache_tool(candidates, *, allowed_root):
    allowed = Path(allowed_root).resolve(strict=True)
    for raw in candidates:
        candidate = Path(raw)
        if not candidate.exists():
            continue
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(allowed):
            raise ValueError(f'Cache generator escapes trusted Lmod root {allowed}: {resolved}')
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f'Cache generator is not a regular file: {resolved}')
        if info.st_mode & 0o002:
            raise ValueError(f'Cache generator is world-writable: {resolved}')
        if not os.access(resolved, os.X_OK):
            raise ValueError(f'Cache generator is not executable: {resolved}')
        return resolved
    raise ValueError(
        'No executable upstream update_lmod_system_cache_files found in: '
        + ', '.join(str(p) for p in candidates)
    )


def _is_managed_cache_name(name):
    return (
        name in (
            LOCK_FILENAME,
            TIMESTAMP_FILENAME,
            OLD_TIMESTAMP_FILENAME,
            'spiderT.lua',
            'spiderT.old.lua',
            BACKUP_DIR_NAME,
        )
        or name.startswith('spiderT.luac_')
        or name.startswith('spiderT.old.luac_')
    )


def preflight(config, *, require_writable=False):
    """Validate directories, modulepath parity, generator binary, and write permissions."""
    cache_dir = Path(config.cache_dir)
    if cache_dir.is_symlink() or not cache_dir.is_dir():
        raise ValueError(f'Shared Lmod cache directory must be a real directory: {cache_dir}')
    cache_stat = cache_dir.stat()
    if cache_stat.st_mode & 0o002:
        raise ValueError(f'Unsafe world-writable Lmod cache directory: {cache_dir}')

    verify_modulespath(config.modulespath_file, config.module_roots)
    for root in config.module_roots:
        root_path = Path(root)
        if not root_path.is_dir():
            raise ValueError(f'Required site module root is missing: {root_path}')

    tool = resolve_cache_tool(config.cache_tool_candidates, allowed_root=config.allowed_lmod_root)

    for entry in sorted(cache_dir.iterdir(), key=lambda p: p.name):
        if _is_managed_cache_name(entry.name) and entry.is_symlink():
            raise ValueError(f'Refusing symlink cache file: {entry}')

    backup_root = cache_dir / BACKUP_DIR_NAME
    if os.path.lexists(backup_root):
        if backup_root.is_symlink() or not backup_root.is_dir():
            raise ValueError(f'Backup root must be a real directory: {backup_root}')
        if backup_root.stat().st_mode & 0o002:
            raise ValueError(f'Unsafe world-writable backup directory: {backup_root}')
        pointer_path = backup_root / BACKUP_POINTER_NAME
        if os.path.lexists(pointer_path) and pointer_path.is_symlink():
            raise ValueError(f'Refusing symlink backup pointer: {pointer_path}')
        in_progress_path = backup_root / BACKUP_IN_PROGRESS_NAME
        if os.path.lexists(in_progress_path) and in_progress_path.is_symlink():
            raise ValueError(f'Refusing symlink publish marker: {in_progress_path}')

    lock_path = cache_dir / LOCK_FILENAME
    timestamp_path = cache_dir / TIMESTAMP_FILENAME
    writable = os.access(cache_dir, os.W_OK | os.X_OK)
    root_squash_risk = os.geteuid() == 0 and cache_stat.st_uid != 0
    if require_writable:
        if root_squash_risk:
            raise PermissionError(
                f'Refusing to refresh {cache_dir} as root when directory owner is '
                f'{owner_label(cache_stat.st_uid, cache_stat.st_gid)} (NFS root_squash). '
                'Run as the cache owner instead.'
            )
        if not writable:
            raise PermissionError(
                f'Cannot write {cache_dir} as {current_username()} (owner is '
                f'{owner_label(cache_stat.st_uid, cache_stat.st_gid)}). '
                'Use the restricted sudo helper as the cache owner.'
            )
    return {
        'cache_dir': cache_dir,
        'cache_stat': cache_stat,
        'cache_tool': tool,
        'lock_path': lock_path,
        'timestamp_path': timestamp_path,
        'writable': writable,
        'root_squash_risk': root_squash_risk,
    }


@contextmanager
def cache_lock(lock_path, *, timeout=DEFAULT_LOCK_TIMEOUT):
    """Requires one permanent lock inode and server-mediated locking on every client."""
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    descriptor = os.open(lock_path, flags, 0o644)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f'Lock path is not a regular file: {lock_path}')
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f'Timed out waiting for shared Lmod cache lock: {lock_path}'
                    ) from None
                time.sleep(0.05)

        def check_lock():
            if not os.path.samestat(os.fstat(descriptor), os.stat(lock_path)):
                raise RuntimeError(f'Shared cache lock replaced: {lock_path}')

        check_lock()
        try:
            os.ftruncate(descriptor, 0)
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.write(
                descriptor,
                f'pid={os.getpid()} host={socket.gethostname()} user={current_username()}\n'.encode('utf-8'),
            )
            os.fsync(descriptor)
        except OSError:
            pass
        try:
            yield check_lock
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def sanitized_environment(stage_dir):
    """Build a minimal environment from scratch so caller env cannot influence Lmod/Lua."""
    try:
        pw = pwd.getpwuid(os.geteuid())
        home, user = pw.pw_dir, pw.pw_name
    except KeyError:
        home, user = str(stage_dir), str(os.geteuid())
    return {
        'PATH': FIXED_PATH,
        'HOME': home,
        'USER': user,
        'LOGNAME': user,
        'LANG': 'C.UTF-8',
        'LC_ALL': 'C.UTF-8',
        'TMPDIR': str(stage_dir),
        # The shared module roots contain Tcl as well as Lua modulefiles.
        'LMOD_ALLOW_TCL_MFILES': 'yes',
        'LMOD_IGNORE_CACHE': 'yes',
        'LMOD_PAGER': 'cat',
        'LMOD_COLORIZE': 'no',
    }


def validate_staged_outputs(stage_dir):
    """Validate staged spider cache files and Lmod's mtime freshness ordering."""
    stage = Path(stage_dir)
    spider_lua = stage / 'spiderT.lua'
    timestamp = stage / TIMESTAMP_FILENAME
    for required in (spider_lua, timestamp):
        if required.is_symlink() or not required.is_file():
            raise RuntimeError(f'Upstream cache generator did not produce regular file: {required.name}')

    lua_bytes = spider_lua.read_bytes()
    if not lua_bytes or b'spiderT' not in lua_bytes:
        raise RuntimeError('Generated spiderT.lua is empty or missing spiderT table')

    ts_mtime_ns = timestamp.stat().st_mtime_ns
    lua_mtime_ns = spider_lua.stat().st_mtime_ns
    if lua_mtime_ns < ts_mtime_ns:
        raise RuntimeError(
            f'Invalid Lmod cache timestamp order: spiderT.lua ({lua_mtime_ns}) '
            f'is older than {TIMESTAMP_FILENAME} ({ts_mtime_ns})'
        )

    luac_files = []
    for entry in sorted(stage.iterdir(), key=lambda p: p.name):
        if not entry.name.startswith('spiderT.luac_'):
            continue
        if entry.is_symlink() or not entry.is_file():
            raise RuntimeError(f'Unexpected non-regular compiled cache file: {entry.name}')
        st = entry.stat()
        if st.st_size == 0:
            raise RuntimeError(f'Generated compiled cache file is empty: {entry.name}')
        if st.st_mtime_ns < ts_mtime_ns:
            raise RuntimeError(
                f'Invalid Lmod cache timestamp order: {entry.name} ({st.st_mtime_ns}) '
                f'is older than {TIMESTAMP_FILENAME} ({ts_mtime_ns})'
            )
        luac_files.append(entry)

    return spider_lua, luac_files, timestamp


def _prepare_staged_file(path, mode=0o644):
    st = path.stat()
    os.chmod(path, mode)
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    # Preserve exact upstream mtime_ns ordering between spiderT.* and system.txt.
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def _atomic_copy_preserving_mtime(source, destination, mode=0o644):
    if not source.exists() or source.is_symlink() or not source.is_file():
        return None
    st = source.stat()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb',
            dir=destination.parent,
            prefix=f'.{destination.name}.copy-',
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            with source.open('rb') as reader:
                shutil.copyfileobj(reader, stream)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        os.utime(temporary, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination


def _fsync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _list_live_luac(cache_dir):
    return [
        p for p in sorted(cache_dir.iterdir(), key=lambda item: item.name)
        if p.name.startswith('spiderT.luac_') and p.is_file() and not p.is_symlink()
    ]


def _list_legacy_old_files(cache_dir):
    """Find any legacy top-level spiderT.old.* / system.old.txt files visible to Lmod Cache.lua."""
    return [
        p for p in sorted(cache_dir.iterdir(), key=lambda item: item.name)
        if (
            p.name in ('spiderT.old.lua', OLD_TIMESTAMP_FILENAME)
            or p.name.startswith('spiderT.old.luac_')
        )
        and p.is_file()
        and not p.is_symlink()
    ]


def _atomic_write_text(path, content, *, mode=0o644):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=path.parent,
            prefix=f'.{path.name}.tmp-',
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def _ensure_backup_root(cache_dir):
    backup_root = cache_dir / BACKUP_DIR_NAME
    if os.path.lexists(backup_root):
        if backup_root.is_symlink() or not backup_root.is_dir():
            raise ValueError(f'Backup root must be a real directory: {backup_root}')
        if backup_root.stat().st_mode & 0o002:
            raise ValueError(f'Unsafe world-writable backup directory: {backup_root}')
        pointer_path = backup_root / BACKUP_POINTER_NAME
        if os.path.lexists(pointer_path) and pointer_path.is_symlink():
            raise ValueError(f'Refusing symlink backup pointer: {pointer_path}')
        in_progress_path = backup_root / BACKUP_IN_PROGRESS_NAME
        if os.path.lexists(in_progress_path) and in_progress_path.is_symlink():
            raise ValueError(f'Refusing symlink publish marker: {in_progress_path}')
        return backup_root
    backup_root.mkdir(mode=0o700)
    os.chmod(backup_root, 0o700)
    _fsync_directory(cache_dir)
    return backup_root


def _snapshot_live_generation(cache_dir, snapshot_dir):
    """Copy the complete currently-live generation (lua, all luac_*, system.txt) with mtimes."""
    snapshot_dir.mkdir(mode=0o700, exist_ok=True)
    saved = {'lua': None, 'luac': [], 'timestamp': None}
    live_lua = cache_dir / 'spiderT.lua'
    if live_lua.is_file() and not live_lua.is_symlink():
        saved['lua'] = _atomic_copy_preserving_mtime(live_lua, snapshot_dir / 'spiderT.lua')
    for luac in _list_live_luac(cache_dir):
        copied = _atomic_copy_preserving_mtime(luac, snapshot_dir / luac.name)
        if copied is not None:
            saved['luac'].append(copied)
    live_ts = cache_dir / TIMESTAMP_FILENAME
    if live_ts.is_file() and not live_ts.is_symlink():
        saved['timestamp'] = _atomic_copy_preserving_mtime(live_ts, snapshot_dir / TIMESTAMP_FILENAME)
    _fsync_directory(snapshot_dir)
    return saved


def _prepare_backup_generation(cache_dir, backup_root):
    """Prepare a complete, manifest-verified backup generation outside Lmod's scan paths.

    Both the new immutable generation directory and a pre-fsynced temporary pointer file are
    written before mutating either live cache files or the active backup pointer, so a partial
    write failure never damages live files or the previously committed backup generation.
    """
    live_lua = cache_dir / 'spiderT.lua'
    live_ts = cache_dir / TIMESTAMP_FILENAME
    if (
        live_lua.is_symlink()
        or not live_lua.is_file()
        or live_ts.is_symlink()
        or not live_ts.is_file()
    ):
        return None

    gen_id = f'{BACKUP_GEN_PREFIX}{uuid.uuid4().hex}'
    gen_dir = backup_root / gen_id
    pointer_tmp = None
    revert_pointer_tmp = None
    prev_gen_id = None
    existing_pointer = backup_root / BACKUP_POINTER_NAME
    if existing_pointer.is_file() and not existing_pointer.is_symlink():
        candidate_prev = existing_pointer.read_text(encoding='utf-8').strip()
        if BACKUP_GEN_RE.fullmatch(candidate_prev):
            prev_gen_id = candidate_prev
    try:
        gen_dir.mkdir(mode=0o700)
        os.chmod(gen_dir, 0o700)
        copied_lua = _atomic_copy_preserving_mtime(live_lua, gen_dir / 'spiderT.lua', 0o644)
        copied_luac = []
        luac_manifest = {}
        for luac in _list_live_luac(cache_dir):
            copied = _atomic_copy_preserving_mtime(luac, gen_dir / luac.name, 0o644)
            if copied is not None:
                copied_luac.append(copied)
                luac_manifest[copied.name] = {
                    'sha256': sha256_file(copied),
                    'mtime_ns': copied.stat().st_mtime_ns,
                }
        copied_ts = _atomic_copy_preserving_mtime(live_ts, gen_dir / TIMESTAMP_FILENAME, 0o644)

        manifest = {
            'generation_id': gen_id,
            'spider_lua': {
                'name': 'spiderT.lua',
                'sha256': sha256_file(copied_lua),
                'mtime_ns': copied_lua.stat().st_mtime_ns,
            },
            'timestamp': {
                'name': TIMESTAMP_FILENAME,
                'sha256': sha256_file(copied_ts),
                'mtime_ns': copied_ts.stat().st_mtime_ns,
            },
            'luac': luac_manifest,
        }
        _atomic_write_text(
            gen_dir / BACKUP_MANIFEST_NAME,
            json.dumps(manifest, indent=2, sort_keys=True) + '\n',
            mode=0o644,
        )
        _fsync_directory(gen_dir)

        def write_temp_pointer(target_gen_id):
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=backup_root,
                prefix=f'.{BACKUP_POINTER_NAME}.tmp-',
                delete=False,
            ) as stream:
                tmp_path = Path(stream.name)
                stream.write(target_gen_id + '\n')
                stream.flush()
                os.fsync(stream.fileno())
                os.fchmod(stream.fileno(), 0o600)
            return tmp_path

        pointer_tmp = write_temp_pointer(gen_id)
        if prev_gen_id is not None:
            revert_pointer_tmp = write_temp_pointer(prev_gen_id)
        _fsync_directory(backup_root)
    except BaseException:
        if pointer_tmp is not None:
            pointer_tmp.unlink(missing_ok=True)
        if revert_pointer_tmp is not None:
            revert_pointer_tmp.unlink(missing_ok=True)
        shutil.rmtree(gen_dir, ignore_errors=True)
        raise

    return {
        'gen_id': gen_id,
        'gen_dir': gen_dir,
        'pointer_tmp': pointer_tmp,
        'revert_pointer_tmp': revert_pointer_tmp,
        'snapshot': {
            'lua': copied_lua,
            'luac': copied_luac,
            'timestamp': copied_ts,
        },
    }


def _prune_stale_backup_generations(backup_root, *, keep_gen_id):
    for entry in sorted(backup_root.iterdir(), key=lambda item: item.name):
        if entry.name == BACKUP_POINTER_NAME or entry.name == keep_gen_id:
            continue
        if entry.name.startswith(BACKUP_GEN_PREFIX) and entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        elif entry.name.startswith(f'.{BACKUP_POINTER_NAME}.tmp-') and entry.is_file() and not entry.is_symlink():
            entry.unlink(missing_ok=True)
    _fsync_directory(backup_root)


def _restore_live_from_snapshot(cache_dir, snapshot, *, move=False):
    """Restore an entire live generation from an intact snapshot (lua, all luac_*, system.txt).

    When rolling back to an earlier system.txt timestamp (cross-second rollback), write the
    earlier system.txt FIRST so every live spiderT.* file keeps mtime >= system.txt throughout
    the transition and Lmod readers never skip the system cache.
    """
    def place(src, dst):
        if move:
            os.replace(src, dst)
        else:
            _atomic_copy_preserving_mtime(src, dst, 0o644)

    live_ts = cache_dir / TIMESTAMP_FILENAME
    ts_placed_early = False
    if (
        snapshot['timestamp'] is not None
        and live_ts.is_file()
        and not live_ts.is_symlink()
        and snapshot['timestamp'].stat().st_mtime_ns < live_ts.stat().st_mtime_ns
    ):
        place(snapshot['timestamp'], live_ts)
        ts_placed_early = True

    # Remove any legacy top-level spiderT.old.* and live spiderT.luac_* first so no stale ABI
    # or legacy backup file can shadow spiderT.lua during or after restore.
    for legacy in _list_legacy_old_files(cache_dir):
        legacy.unlink(missing_ok=True)
    for existing in _list_live_luac(cache_dir):
        existing.unlink(missing_ok=True)

    live_lua = cache_dir / 'spiderT.lua'
    if snapshot['lua'] is not None:
        place(snapshot['lua'], live_lua)
    else:
        live_lua.unlink(missing_ok=True)

    for luac in snapshot['luac']:
        place(luac, cache_dir / luac.name)

    if not ts_placed_early:
        if snapshot['timestamp'] is not None:
            place(snapshot['timestamp'], live_ts)
        else:
            live_ts.unlink(missing_ok=True)

    _fsync_directory(cache_dir)


def _load_verified_backup_generation(cache_dir):
    """Load and cryptographically verify the active whole-generation backup directory."""
    backup_root = cache_dir / BACKUP_DIR_NAME
    if backup_root.is_symlink() or not backup_root.is_dir():
        raise RuntimeError(f'Previous generation backup directory missing: {backup_root}')

    pointer_path = backup_root / BACKUP_POINTER_NAME
    if pointer_path.is_symlink() or not pointer_path.is_file():
        raise RuntimeError(f'Previous generation backup pointer missing: {pointer_path}')

    gen_id = pointer_path.read_text(encoding='utf-8').strip()
    if not BACKUP_GEN_RE.fullmatch(gen_id):
        raise RuntimeError(f'Invalid previous generation backup pointer value: {gen_id!r}')

    gen_dir = backup_root / gen_id
    if gen_dir.is_symlink() or not gen_dir.is_dir():
        raise RuntimeError(f'Previous generation backup missing: {gen_dir}')

    manifest_path = gen_dir / BACKUP_MANIFEST_NAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RuntimeError(f'Previous generation backup manifest missing: {manifest_path}')

    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f'Previous generation backup manifest unreadable: {error}') from error

    if not isinstance(manifest, dict) or manifest.get('generation_id') != gen_id:
        raise RuntimeError(f'Previous generation backup manifest ID mismatch in {manifest_path}')

    def verify_entry(filename, spec):
        if not isinstance(spec, dict) or 'sha256' not in spec or 'mtime_ns' not in spec:
            raise RuntimeError(f'Corrupt manifest entry for {filename} in {manifest_path}')
        target = gen_dir / filename
        if target.is_symlink() or not target.is_file():
            raise RuntimeError(f'Missing backup file {filename} in {gen_dir}')
        if sha256_file(target) != spec['sha256']:
            raise RuntimeError(f'Checksum mismatch for backup file {target}')
        if target.stat().st_mtime_ns != int(spec['mtime_ns']):
            raise RuntimeError(f'Timestamp mismatch for backup file {target}')
        return target

    lua_path = verify_entry('spiderT.lua', manifest.get('spider_lua'))
    ts_path = verify_entry(TIMESTAMP_FILENAME, manifest.get('timestamp'))
    luac_spec = manifest.get('luac')
    if not isinstance(luac_spec, dict):
        raise RuntimeError(f'Corrupt luac manifest map in {manifest_path}')

    actual_luac_names = sorted(
        p.name for p in gen_dir.iterdir()
        if p.name.startswith('spiderT.luac_')
    )
    expected_luac_names = sorted(luac_spec.keys())
    if actual_luac_names != expected_luac_names:
        raise RuntimeError(
            f'Backup luac set mismatch in {gen_dir}: found {actual_luac_names}, expected {expected_luac_names}'
        )
    luac_paths = [verify_entry(name, luac_spec[name]) for name in expected_luac_names]
    return {
        'gen_id': gen_id,
        'gen_dir': gen_dir,
        'lua': lua_path,
        'luac': luac_paths,
        'timestamp': ts_path,
    }


def atomic_publish(stage_dir, cache_dir, spider_lua, luac_files, timestamp):
    """Publish under the writer lock. Only individual renames are atomic to readers.

    1. Unless recovering from a previously interrupted live publish (detected via the locked
       ``.sai-lmod-cache-backups/.publish-in-progress`` marker), prepare a complete,
       manifest-verified backup of the currently live generation inside
       ``.sai-lmod-cache-backups/gen-<id>/`` plus pre-fsynced forward/revert pointer files.
    2. Flip ``.sai-lmod-cache-backups/current`` to the complete backup of B and record
       ``.publish-in-progress`` BEFORE touching live files. If a previous publish crashed
       mid-live-write, skip overwriting the backup so ``current`` continues protecting the
       intact previous generation B across direct retries.
    3. Purge legacy top-level ``spiderT.old.*`` / ``system.old.txt`` and prior live
       ``spiderT.luac_*``, then replace ``spiderT.lua``, new ``spiderT.luac_*``, and
       ``system.txt``. Clear ``.publish-in-progress`` and prune stale ``gen-*`` directories
       only after the live directory is completely committed and fsynced.
    """
    for staged in (spider_lua, *luac_files, timestamp):
        _prepare_staged_file(staged, 0o644)

    backup_root = _ensure_backup_root(cache_dir)
    in_progress_path = backup_root / BACKUP_IN_PROGRESS_NAME
    recovering_interrupted = os.path.lexists(in_progress_path)
    preserved_backup_id = None

    if recovering_interrupted:
        marker = in_progress_path.read_text(encoding='utf-8').strip()
        if marker != 'initial':
            preserved_backup_id = _load_verified_backup_generation(cache_dir)['gen_id']
            if marker.removeprefix('rollback:') != preserved_backup_id:
                raise ValueError('Interrupted publication does not match the recovery backup')
        # Previous live publish crashed mid-way: live files may be half-written, while
        # .sai-lmod-cache-backups/current already holds the intact prior generation B.
        # Never overwrite or prune B on retry; preserve it until the new live generation commits.
        prepared = None
        rollback_snapshot = _snapshot_live_generation(cache_dir, Path(stage_dir) / 'prev-generation')
    else:
        prepared = _prepare_backup_generation(cache_dir, backup_root)
        if prepared is not None:
            rollback_snapshot = prepared['snapshot']
        else:
            rollback_snapshot = _snapshot_live_generation(cache_dir, Path(stage_dir) / 'prev-generation')

    live_mutated = False
    live_committed = False
    try:
        # Step 1: Flip active backup pointer to complete backup of B and write the locked
        # .publish-in-progress marker BEFORE mutating live files to C (leaving prior backup A
        # intact on disk until C completes).
        if prepared is not None:
            os.replace(prepared['pointer_tmp'], backup_root / BACKUP_POINTER_NAME)
            _fsync_directory(backup_root)

        if not recovering_interrupted:
            marker_body = (prepared['gen_id'] if prepared is not None else 'initial') + '\n'
            _atomic_write_text(in_progress_path, marker_body, mode=0o600)
            _fsync_directory(backup_root)

        # Step 2: Purge any legacy top-level spiderT.old.* / system.old.txt FIRST so Lmod's
        # Cache.lua (which checks spiderT.old.luac_<abi> ahead of spiderT.lua) can never load
        # stale or grandparent bytecode during or after publication.
        live_mutated = True
        for legacy in _list_legacy_old_files(cache_dir):
            legacy.unlink()

        # Step 3: Remove every prior live compiled bytecode file BEFORE updating spiderT.lua.
        # Readers can fall back to Lua. Other NFS clients can still cache older names.
        for existing in _list_live_luac(cache_dir):
            existing.unlink()

        # Step 4: Replace spiderT.lua, install all Gen-2 compiled bytecode files, then system.txt.
        os.replace(spider_lua, cache_dir / 'spiderT.lua')
        for luac in luac_files:
            os.replace(luac, cache_dir / luac.name)
        os.replace(timestamp, cache_dir / TIMESTAMP_FILENAME)
        _fsync_directory(cache_dir)
        live_committed = True
    except BaseException:
        if not live_committed:
            # Keep the pointed-to generation intact until recovery itself is durable.
            # If recovery also fails, a retry can still use the complete backup.
            if live_mutated:
                _restore_live_from_snapshot(cache_dir, rollback_snapshot, move=prepared is None)
            if not recovering_interrupted:
                in_progress_path.unlink(missing_ok=True)
                _fsync_directory(backup_root)
            if prepared is not None:
                # A failed NFS rename may have taken effect on the server.
                # If the read also fails, leave both generations intact.
                pointer = backup_root / BACKUP_POINTER_NAME
                try:
                    current = pointer.read_text(encoding='utf-8').strip()
                except FileNotFoundError:
                    current = None
                if current == prepared['gen_id']:
                    if prepared['revert_pointer_tmp'] is not None:
                        os.replace(prepared['revert_pointer_tmp'], pointer)
                    else:
                        pointer.unlink(missing_ok=True)
                    _fsync_directory(backup_root)
                prepared['pointer_tmp'].unlink(missing_ok=True)
                if prepared['revert_pointer_tmp'] is not None:
                    prepared['revert_pointer_tmp'].unlink(missing_ok=True)
                shutil.rmtree(prepared['gen_dir'], ignore_errors=True)
        raise

    # Live directory is completely committed and fsynced: clear .publish-in-progress and prune
    # superseded backup generations while preserving the active backup generation.
    in_progress_path.unlink(missing_ok=True)
    _fsync_directory(backup_root)
    keep_gen_id = prepared['gen_id'] if prepared is not None else preserved_backup_id
    if keep_gen_id is not None:
        _prune_stale_backup_generations(backup_root, keep_gen_id=keep_gen_id)


def restore_previous_generation(config=None):
    """Restore the verified previous backup generation under the writer lock."""
    config = config or load_site_config()
    state = preflight(config, require_writable=True)
    cache_dir = state['cache_dir']

    with cache_lock(state['lock_path'], timeout=config.lock_timeout) as check_lock:
        verified = _load_verified_backup_generation(cache_dir)

        stage_dir = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=cache_dir))
        try:
            os.chmod(stage_dir, 0o700)
            restore_dir = stage_dir / 'restore-generation'
            restore_dir.mkdir(mode=0o700)
            restored_snapshot = {
                'lua': _atomic_copy_preserving_mtime(verified['lua'], restore_dir / 'spiderT.lua', 0o644),
                'luac': [
                    _atomic_copy_preserving_mtime(luac, restore_dir / luac.name, 0o644)
                    for luac in verified['luac']
                ],
                'timestamp': _atomic_copy_preserving_mtime(
                    verified['timestamp'],
                    restore_dir / TIMESTAMP_FILENAME,
                    0o644,
                ),
            }

            current_snapshot = _snapshot_live_generation(cache_dir, stage_dir / 'pre-rollback')
            backup_root = cache_dir / BACKUP_DIR_NAME
            in_progress_path = backup_root / BACKUP_IN_PROGRESS_NAME
            had_in_progress = os.path.lexists(in_progress_path)
            # Share the locked .publish-in-progress marker BEFORE the first live write so an
            # abrupt crash mid-rollback prevents a subsequent refresh from overwriting verified B
            # with a half-restored live directory.
            check_lock()
            _atomic_write_text(in_progress_path, f'rollback:{verified["gen_id"]}\n', mode=0o600)
            _fsync_directory(backup_root)
            try:
                _restore_live_from_snapshot(cache_dir, restored_snapshot, move=True)
            except BaseException:
                _restore_live_from_snapshot(cache_dir, current_snapshot, move=True)
                if not had_in_progress:
                    in_progress_path.unlink(missing_ok=True)
                    _fsync_directory(backup_root)
                raise

            in_progress_path.unlink(missing_ok=True)
            _fsync_directory(backup_root)

            receipt = _build_receipt(cache_dir, state['cache_tool'])
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
    return receipt


def _build_receipt(cache_dir, cache_tool):
    live_lua = cache_dir / 'spiderT.lua'
    live_ts = cache_dir / TIMESTAMP_FILENAME
    return {
        'host': socket.gethostname(),
        'user': current_username(),
        'cache_dir': str(cache_dir),
        'cache_tool': str(cache_tool),
        'spider_lua_sha256': sha256_file(live_lua),
        'spider_lua_bytes': live_lua.stat().st_size,
        'system_txt_mtime_ns': live_ts.stat().st_mtime_ns,
        'luac': {
            p.name: sha256_file(p)
            for p in _list_live_luac(cache_dir)
        },
    }


def run_check(config=None):
    config = config or load_site_config()
    state = preflight(config, require_writable=False)
    cache_dir = state['cache_dir']
    ts_path = state['timestamp_path']
    lua_path = cache_dir / 'spiderT.lua'
    print(f'host={socket.gethostname()} user={current_username()} euid={os.geteuid()}')
    print(
        f'cache_dir={cache_dir} owner={owner_label(state["cache_stat"].st_uid, state["cache_stat"].st_gid)} '
        f'mode={stat.S_IMODE(state["cache_stat"].st_mode):04o}'
    )
    print(f'cache_tool={state["cache_tool"]}')
    print(f'modulespath={config.modulespath_file} roots={":".join(str(p) for p in config.module_roots)}')
    if lua_path.is_file() and not lua_path.is_symlink():
        print(f'spiderT.lua sha256={sha256_file(lua_path)} bytes={lua_path.stat().st_size}')
    if ts_path.is_file() and not ts_path.is_symlink():
        print(f'system.txt mtime_ns={ts_path.stat().st_mtime_ns}')
    if state['root_squash_risk']:
        raise PermissionError(
            f'Running as root against non-root-owned {cache_dir} '
            f'({owner_label(state["cache_stat"].st_uid, state["cache_stat"].st_gid)}) '
            'will fail under NFS root_squash; run as the cache owner.'
        )
    if not state['writable']:
        raise PermissionError(
            f'Cannot write {cache_dir} as {current_username()}; '
            'use sudo -n -u <cache_owner> /usr/local/libexec/sai-lmod-cache-refresh --refresh'
        )
    print('LMOD_CACHE_REFRESH_READY')
    return state


def run_refresh(config=None):
    config = config or load_site_config()
    state = preflight(config, require_writable=True)
    cache_dir = state['cache_dir']
    modulepath = ':'.join(str(p) for p in config.module_roots)

    with cache_lock(state['lock_path'], timeout=config.lock_timeout) as check_lock:
        stage_dir = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=cache_dir))
        try:
            os.chmod(stage_dir, 0o700)
            command = [
                str(state['cache_tool']),
                '-d',
                str(stage_dir),
                '-t',
                str(stage_dir / TIMESTAMP_FILENAME),
                modulepath,
            ]
            result = subprocess.run(
                command,
                cwd=str(stage_dir),
                env=sanitized_environment(stage_dir),
                text=True,
                capture_output=True,
                timeout=config.tool_timeout,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or '').strip()
                raise RuntimeError(
                    f'Upstream cache generator exited {result.returncode}'
                    + (f': {detail}' if detail else '')
                )
            spider_lua, luac_files, timestamp = validate_staged_outputs(stage_dir)
            check_lock()
            atomic_publish(stage_dir, cache_dir, spider_lua, luac_files, timestamp)
            # Compute publication receipt while STILL holding the exclusive write lock so
            # concurrent writers never observe each other's subsequent generation hashes.
            receipt = _build_receipt(cache_dir, state['cache_tool'])
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    print(
        f'host={receipt["host"]} user={receipt["user"]} '
        f'spiderT.lua_sha256={receipt["spider_lua_sha256"]} bytes={receipt["spider_lua_bytes"]} '
        f'system_txt_mtime_ns={receipt["system_txt_mtime_ns"]}'
    )
    for name, digest in receipt['luac'].items():
        print(f'{name}_sha256={digest}')
    print('LMOD_SYSTEM_CACHE_REFRESHED')
    return receipt


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        action = '--check'
    elif len(args) == 1 and args[0] in ('--check', '--refresh'):
        action = args[0]
    else:
        print('Usage: sai-lmod-cache-refresh [--check|--refresh]', file=sys.stderr)
        return 2
    try:
        if action == '--check':
            run_check()
        else:
            run_refresh()
    except (OSError, ValueError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
