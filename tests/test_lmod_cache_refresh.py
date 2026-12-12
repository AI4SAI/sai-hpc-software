"""Offline isolated tests for the restricted shared Lmod cache refresher and installer."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
REFRESH_PATH = ROOT / 'deployment/lmod-cache/refresh.py'
REFRESH_SH = ROOT / 'deployment/lmod-cache/refresh.sh'
INSTALL_PATH = ROOT / 'deployment/lmod-cache/install.py'
INSTALL_SH = ROOT / 'deployment/lmod-cache/install.sh'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REFRESH = load_module('lmod_cache_refresh', REFRESH_PATH)
INSTALL = load_module('lmod_cache_install', INSTALL_PATH)


def write_fake_cache_tool(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!/usr/bin/env python3\n' + body, encoding='utf-8')
    path.chmod(0o755)
    return path


def simulate_lmod_reader(cache_dir, lua_abi):
    """Mirror upstream Lmod 9.x Cache.lua fileA scan and integer-second mtime validation verbatim.

    Upstream Lmod Cache.lua scans top-level cache_dir in exact priority order:
      1. spiderT.luac_<abi>
      2. spiderT.old.luac_<abi>
      3. spiderT.lua
      4. spiderT.old.lua
    picking the FIRST existing non-empty file and checking int(mtime) >= int(system.txt mtime).
    """
    ts = cache_dir / REFRESH.TIMESTAMP_FILENAME
    ts_sec = int(ts.stat().st_mtime)
    for name in (
        f'spiderT.luac_{lua_abi}',
        f'spiderT.old.luac_{lua_abi}',
        'spiderT.lua',
        'spiderT.old.lua',
    ):
        candidate = cache_dir / name
        if candidate.is_file() and candidate.stat().st_size > 0:
            if int(candidate.stat().st_mtime) < ts_sec:
                return ('skipped_stale', name, None)
            kind = 'luac' if '.luac_' in name else 'lua'
            return (kind, name, candidate.read_bytes())
    return ('missing', None, None)


def seed_generation(cache_dir, *, lua_text, luac_map, mtime_ns):
    """Write a complete live generation (spiderT.lua, spiderT.luac_*, system.txt) with exact mtime."""
    for existing in REFRESH._list_live_luac(cache_dir):
        existing.unlink()
    ts_path = cache_dir / REFRESH.TIMESTAMP_FILENAME
    lua_path = cache_dir / 'spiderT.lua'
    ts_path.write_bytes(b'')
    lua_path.write_text(lua_text, encoding='utf-8')
    written = [ts_path, lua_path]
    for name, payload in luac_map.items():
        luac_path = cache_dir / name
        luac_path.write_bytes(payload)
        written.append(luac_path)
    for path in written:
        path.chmod(0o644)
        os.utime(path, ns=(mtime_ns, mtime_ns))


def seed_hidden_backup(cache_dir, *, lua_text, luac_map, mtime_ns):
    """Create a complete committed hidden backup generation via refresh.py's own preparation flow."""
    backup_root = REFRESH._ensure_backup_root(cache_dir)
    # Stage temporarily in live, prepare+commit backup, leaving caller to write subsequent live gen.
    seed_generation(cache_dir, lua_text=lua_text, luac_map=luac_map, mtime_ns=mtime_ns)
    prepared = REFRESH._prepare_backup_generation(cache_dir, backup_root)
    assert prepared is not None
    os.replace(prepared['pointer_tmp'], backup_root / REFRESH.BACKUP_POINTER_NAME)
    REFRESH._prune_stale_backup_generations(backup_root, keep_gen_id=prepared['gen_id'])
    return prepared['gen_id']


class RestrictedLmodCacheRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='sai-lmod-cache-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.lmod_root = self.root / 'opt/modules/lmod'
        self.cache_dir = self.lmod_root / 'cache'
        self.cache_dir.mkdir(parents=True)
        self.cache_dir.chmod(0o755)

        self.module_roots = tuple(
            self.root / 'opt/modules/modulefiles' / name
            for name in ('apps', 'devtools', 'compiler', 'mathlib', 'mpi')
        )
        for mroot in self.module_roots:
            mroot.mkdir(parents=True)
            mroot.chmod(0o755)

        self.modulespath_file = self.root / 'etc/lmod/.modulespath'
        self.modulespath_file.parent.mkdir(parents=True)
        self.modulespath_file.write_text(
            '# Site public module roots\n' + '\n'.join(str(p) for p in self.module_roots) + '\n',
            encoding='utf-8',
        )

        # Standard shared symlink /opt/modules/lmod/lmod -> current release directory.
        self.tool_real = self.lmod_root / 'release-a/libexec/update_lmod_system_cache_files'
        self.tool_link_dir = self.lmod_root / 'lmod'
        self.tool_link_dir.symlink_to('release-a')
        self.tool_candidate = self.tool_link_dir / 'libexec/update_lmod_system_cache_files'
        self.env_capture = self.root / 'captured-env.json'

        write_fake_cache_tool(
            self.tool_real,
            f"""
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
assert args[0] == '-d' and args[2] == '-t' and len(args) == 5, args
out_dir, ts_file, mpath = Path(args[1]), Path(args[3]), args[4]
if os.environ.get('LMOD_ALLOW_TCL_MFILES') != 'yes':
    sys.exit('Tcl modulefiles would be omitted by a Lua-only default')
Path({str(self.env_capture)!r}).write_text(json.dumps({{
    'env': dict(os.environ),
    'cwd': os.getcwd(),
    'mpath': mpath,
}}, sort_keys=True))
ts_file.write_bytes(b'')
time.sleep(0.02)
(out_dir / 'spiderT.lua').write_text('spiderT = {{ mpath = "' + mpath + '", gen = 2 }}\\n')
(out_dir / 'spiderT.luac_5.3').write_bytes(b'\\x1bLua53-compiled-v2')
""",
        )

        # Seed Gen-0 hidden backup and Gen-1 live cache with deterministic mtimes.
        self.t0 = 1_700_000_000_000_000_000
        self.t1 = 1_700_000_100_000_000_000
        self.gen0_backup_id = seed_hidden_backup(
            self.cache_dir,
            lua_text='spiderT = { gen = 0 }\n',
            luac_map={'spiderT.luac_5.3': b'\x1bLua53-compiled-v0'},
            mtime_ns=self.t0,
        )
        seed_generation(
            self.cache_dir,
            lua_text='spiderT = { gen = 1 }\n',
            luac_map={'spiderT.luac_5.3': b'\x1bLua53-compiled-v1'},
            mtime_ns=self.t1,
        )

    def make_config(self, **overrides):
        params = dict(
            cache_dir=self.cache_dir,
            modulespath_file=self.modulespath_file,
            module_roots=self.module_roots,
            allowed_lmod_root=self.lmod_root,
            cache_tool_candidates=(self.tool_candidate, self.tool_real),
            lock_timeout=5.0,
            tool_timeout=30.0,
        )
        params.update(overrides)
        return REFRESH.RefreshConfig(**params)

    def test_check_is_read_only_and_refresh_publishes_atomically_with_clean_env(self):
        cfg = self.make_config()
        before_entries = sorted(p.name for p in self.cache_dir.iterdir())
        gen1_ts_ns = (self.cache_dir / 'system.txt').stat().st_mtime_ns
        out = io.StringIO()
        with redirect_stdout(out):
            REFRESH.run_check(cfg)
        self.assertIn('LMOD_CACHE_REFRESH_READY', out.getvalue())
        self.assertEqual(sorted(p.name for p in self.cache_dir.iterdir()), before_entries)

        hostile_env = {
            'BASH_ENV': '/tmp/evil.sh',
            'LD_PRELOAD': '/tmp/evil.so',
            'LD_LIBRARY_PATH': '/tmp/evil-lib',
            'LUA_PATH': '/tmp/evil.lua',
            'LUA_CPATH': '/tmp/evil.so',
            'MODULEPATH': '/tmp/attacker-modules',
            'LMOD_RC': '/tmp/evil-lmodrc.lua',
            'PATH': '/tmp/evil-bin:/usr/bin',
        }
        out = io.StringIO()
        with patch.dict(os.environ, hostile_env, clear=False), redirect_stdout(out):
            receipt = REFRESH.run_refresh(cfg)

        self.assertIn('LMOD_SYSTEM_CACHE_REFRESHED', out.getvalue())
        live_lua = self.cache_dir / 'spiderT.lua'
        live_luac = self.cache_dir / 'spiderT.luac_5.3'
        live_ts = self.cache_dir / 'system.txt'
        self.assertIn('gen = 2', live_lua.read_text(encoding='utf-8'))
        self.assertEqual(live_luac.read_bytes(), b'\x1bLua53-compiled-v2')
        # Zero top-level spiderT.old.* / system.old.txt files remain in Lmod's scan range.
        self.assertEqual(REFRESH._list_legacy_old_files(self.cache_dir), [])
        backup = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertIn('gen = 1', backup['lua'].read_text(encoding='utf-8'))
        self.assertEqual([p.name for p in backup['luac']], ['spiderT.luac_5.3'])
        self.assertEqual(backup['luac'][0].read_bytes(), b'\x1bLua53-compiled-v1')
        self.assertEqual(backup['timestamp'].stat().st_mtime_ns, gen1_ts_ns)
        self.assertGreaterEqual(live_lua.stat().st_mtime_ns, live_ts.stat().st_mtime_ns)
        self.assertGreaterEqual(live_luac.stat().st_mtime_ns, live_ts.stat().st_mtime_ns)
        for published in (
            live_lua,
            live_luac,
            live_ts,
            backup['lua'],
            backup['luac'][0],
            backup['timestamp'],
        ):
            self.assertEqual(stat.S_IMODE(published.stat().st_mode), 0o644)
        self.assertEqual(receipt['spider_lua_sha256'], REFRESH.sha256_file(live_lua))
        self.assertEqual(receipt['luac'], {'spiderT.luac_5.3': REFRESH.sha256_file(live_luac)})
        self.assertEqual([p for p in self.cache_dir.iterdir() if p.name.startswith(REFRESH.STAGE_PREFIX)], [])

        captured = json.loads(self.env_capture.read_text(encoding='utf-8'))
        self.assertEqual(captured['mpath'], ':'.join(str(p) for p in self.module_roots))
        self.assertEqual(captured['env']['PATH'], REFRESH.FIXED_PATH)
        self.assertEqual(captured['env']['LMOD_IGNORE_CACHE'], 'yes')
        for forbidden in ('BASH_ENV', 'LD_PRELOAD', 'LD_LIBRARY_PATH', 'LUA_PATH', 'LUA_CPATH', 'MODULEPATH', 'LMOD_RC'):
            self.assertNotIn(forbidden, captured['env'])
        self.assertTrue(captured['env']['TMPDIR'].startswith(str(self.cache_dir / REFRESH.STAGE_PREFIX)))

    def test_cross_abi_publish_purges_orphan_luac_and_tracks_only_current_generation(self):
        # Gen 1 has spiderT.luac_5.3; Gen 2 emits only spiderT.luac_5.4 (cross-second).
        t2 = 1_700_000_200_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2, abi = "5.4" }}\\n')
luac54.write_bytes(b'\\x1bLua54-compiled-v2')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )
        with redirect_stdout(io.StringIO()):
            receipt = REFRESH.run_refresh(self.make_config())

        # Orphan spiderT.luac_5.3 and any top-level spiderT.old.* must be absent.
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.3').exists())
        self.assertEqual(REFRESH._list_legacy_old_files(self.cache_dir), [])
        self.assertTrue((self.cache_dir / 'spiderT.luac_5.4').is_file())
        self.assertEqual(list(receipt['luac'].keys()), ['spiderT.luac_5.4'])

        # Upstream Lmod 9.x Cache.lua reader for Lua 5.3 must cleanly load Gen-2 spiderT.lua
        # (never hit spiderT.old.luac_5.3 -> skipped_stale); Lua 5.4 loads Gen-2 spiderT.luac_5.4.
        mode53, name53, data53 = simulate_lmod_reader(self.cache_dir, '5.3')
        self.assertEqual((mode53, name53), ('lua', 'spiderT.lua'))
        self.assertIn(b'gen = 2', data53)
        mode54, name54, data54 = simulate_lmod_reader(self.cache_dir, '5.4')
        self.assertEqual((mode54, name54), ('luac', 'spiderT.luac_5.4'))
        self.assertEqual(data54, b'\x1bLua54-compiled-v2')

        # Hidden backup directory retains verified Gen-1 (5.3 luac + system.txt) out of Lmod scan range.
        backup1 = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertEqual([p.name for p in backup1['luac']], ['spiderT.luac_5.3'])
        self.assertEqual(backup1['timestamp'].stat().st_mtime_ns, self.t1)

        # Gen 3 produces no luac at all: live luac_5.4 purged, hidden backup rotates atomically to Gen-2.
        t3 = 1_700_000_300_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
lua.write_text('spiderT = {{ gen = 3, abi = "lua-only" }}\\n')
for p in (ts_file, lua):
    os.utime(p, ns=({t3}, {t3}))
""",
        )
        with redirect_stdout(io.StringIO()):
            r3 = REFRESH.run_refresh(self.make_config())
        self.assertEqual(r3['luac'], {})
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.4').exists())
        self.assertEqual(REFRESH._list_legacy_old_files(self.cache_dir), [])
        backup2 = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertEqual([p.name for p in backup2['luac']], ['spiderT.luac_5.4'])
        self.assertEqual(backup2['timestamp'].stat().st_mtime_ns, t2)
        gen_dirs = [
            p.name for p in (self.cache_dir / REFRESH.BACKUP_DIR_NAME).iterdir()
            if p.name.startswith(REFRESH.BACKUP_GEN_PREFIX)
        ]
        self.assertEqual(gen_dirs, [backup2['gen_id']])

    def test_same_second_cross_abi_publish_never_serves_stale_gen1_bytecode(self):
        # Pin Gen 2 to the EXACT SAME integer second as Gen 1 (t1 = 1_700_000_100s).
        t1_same_sec = 1_700_000_100_500_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2, same_second = true }}\\n')
luac54.write_bytes(b'\\x1bLua54-same-sec-v2')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t1_same_sec}, {t1_same_sec}))
""",
        )
        with redirect_stdout(io.StringIO()):
            REFRESH.run_refresh(self.make_config())

        # Same-second Lua 5.3 reader must NOT see Gen-1 via spiderT.luac_5.3 or spiderT.old.luac_5.3.
        self.assertEqual(REFRESH._list_legacy_old_files(self.cache_dir), [])
        mode53, name53, data53 = simulate_lmod_reader(self.cache_dir, '5.3')
        self.assertEqual((mode53, name53), ('lua', 'spiderT.lua'))
        self.assertIn(b'gen = 2', data53)
        mode54, name54, data54 = simulate_lmod_reader(self.cache_dir, '5.4')
        self.assertEqual((mode54, name54), ('luac', 'spiderT.luac_5.4'))
        self.assertEqual(data54, b'\x1bLua54-same-sec-v2')

    def test_same_abi_update_never_exposes_grandparent_generation_to_lmod_reader(self):
        # Also plant legacy top-level spiderT.old.* (Gen-0) to verify upgrade path purges them
        # BEFORE unlinking live spiderT.luac_5.3 so Lmod never reads Gen-0 (grandparent).
        for legacy_name, content in (
            ('spiderT.old.lua', b'spiderT = { gen = 0 }\n'),
            ('spiderT.old.luac_5.3', b'\x1bLua53-compiled-v0'),
            ('system.old.txt', b''),
        ):
            p = self.cache_dir / legacy_name
            p.write_bytes(content)
            p.chmod(0o644)
            # Same second as Gen-1 so a stray spiderT.old.luac_5.3 would pass Lmod's mtime check!
            os.utime(p, ns=(self.t1, self.t1))

        t2 = self.t1 + 50_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac53 = out_dir / 'spiderT.luac_5.3'
lua.write_text('spiderT = {{ gen = 2, abi = "5.3" }}\\n')
luac53.write_bytes(b'\\x1bLua53-compiled-v2')
for p in (ts_file, lua, luac53):
    os.utime(p, ns=({t2}, {t2}))
""",
        )

        observed = []
        real_unlink = Path.unlink
        real_replace = os.replace

        def probe_after_unlink(path_obj, *args, **kwargs):
            result = real_unlink(path_obj, *args, **kwargs)
            if path_obj.parent == self.cache_dir:
                observed.append(('after_unlink:' + path_obj.name, simulate_lmod_reader(self.cache_dir, '5.3')))
            return result

        def probe_after_replace(src, dst):
            result = real_replace(src, dst)
            if Path(dst).parent == self.cache_dir:
                observed.append(('after_replace:' + Path(dst).name, simulate_lmod_reader(self.cache_dir, '5.3')))
            return result

        with patch.object(Path, 'unlink', autospec=True, side_effect=probe_after_unlink), \
             patch.object(REFRESH.os, 'replace', side_effect=probe_after_replace), \
             redirect_stdout(io.StringIO()):
            REFRESH.run_refresh(self.make_config())

        self.assertTrue(observed)
        for step_label, (mode, picked_name, data) in observed:
            with self.subTest(step=step_label, picked=picked_name):
                self.assertIn(mode, ('lua', 'luac'), f'Lmod skipped cache at {step_label}: {picked_name}')
                self.assertNotIn('.old.', picked_name)
                self.assertNotIn(b'gen = 0', data)
                self.assertNotIn(b'compiled-v0', data)
        # Final state serves Gen-2 compiled 5.3 bytecode with zero legacy .old files.
        self.assertEqual(REFRESH._list_legacy_old_files(self.cache_dir), [])
        self.assertEqual(simulate_lmod_reader(self.cache_dir, '5.3'), ('luac', 'spiderT.luac_5.3', b'\x1bLua53-compiled-v2'))

    def test_mid_publish_write_failure_rolls_back_gen1_preserves_old_backup_and_allows_retry(self):
        orig_lua = (self.cache_dir / 'spiderT.lua').read_bytes()
        orig_luac = (self.cache_dir / 'spiderT.luac_5.3').read_bytes()
        orig_ts_ns = (self.cache_dir / 'system.txt').stat().st_mtime_ns
        orig_backup = REFRESH._load_verified_backup_generation(self.cache_dir)
        orig_backup_id = orig_backup['gen_id']
        orig_old_lua = orig_backup['lua'].read_bytes()
        orig_old_luac = orig_backup['luac'][0].read_bytes()
        orig_old_ts_ns = orig_backup['timestamp'].stat().st_mtime_ns

        t2 = 1_700_000_250_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2 }}\\n')
luac54.write_bytes(b'\\x1bLua54-gen2')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )

        real_replace = os.replace
        failed_once = {'triggered': False}

        def fail_on_luac_replace(src, dst):
            # Allow spiderT.lua replace to succeed, then fail mid-publish on spiderT.luac_5.4.
            if not failed_once['triggered'] and Path(dst).name == 'spiderT.luac_5.4':
                failed_once['triggered'] = True
                raise OSError('simulated mid-publish ENOSPC')
            return real_replace(src, dst)

        cfg = self.make_config()
        with patch.object(REFRESH.os, 'replace', side_effect=fail_on_luac_replace):
            with self.assertRaisesRegex(OSError, 'simulated mid-publish ENOSPC'):
                REFRESH.run_refresh(cfg)

        # Live generation must be 100% restored to intact Gen 1 (including exact system.txt mtime).
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), orig_lua)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), orig_luac)
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.4').exists())
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, orig_ts_ns)
        # Pre-existing Gen-0 hidden backup must remain completely untouched and verified.
        backup_after_fail = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertEqual(backup_after_fail['gen_id'], orig_backup_id)
        self.assertEqual(backup_after_fail['lua'].read_bytes(), orig_old_lua)
        self.assertEqual(backup_after_fail['luac'][0].read_bytes(), orig_old_luac)
        self.assertEqual(backup_after_fail['timestamp'].stat().st_mtime_ns, orig_old_ts_ns)

        # Retrying after transient failure succeeds cleanly and switches hidden backup to intact Gen 1.
        with redirect_stdout(io.StringIO()):
            receipt = REFRESH.run_refresh(cfg)
        self.assertIn('gen = 2', (self.cache_dir / 'spiderT.lua').read_text(encoding='utf-8'))
        self.assertTrue((self.cache_dir / 'spiderT.luac_5.4').is_file())
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.3').exists())
        backup_after_retry = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertNotEqual(backup_after_retry['gen_id'], orig_backup_id)
        self.assertEqual(backup_after_retry['lua'].read_bytes(), orig_lua)
        self.assertEqual(backup_after_retry['luac'][0].read_bytes(), orig_luac)
        self.assertEqual(backup_after_retry['timestamp'].stat().st_mtime_ns, orig_ts_ns)
        self.assertEqual(list(receipt['luac'].keys()), ['spiderT.luac_5.4'])

    def test_failed_publish_and_failed_recovery_preserve_last_complete_generation(self):
        cfg = self.make_config()
        original = (self.cache_dir / 'spiderT.lua').read_bytes()
        real_replace = os.replace

        def interrupt_bytecode(src, dst):
            if Path(dst) == self.cache_dir / 'spiderT.luac_5.3':
                raise OSError('bytecode unavailable')
            return real_replace(src, dst)

        with patch.object(REFRESH.os, 'replace', side_effect=interrupt_bytecode):
            with self.assertRaisesRegex(OSError, 'bytecode unavailable'):
                REFRESH.run_refresh(cfg)
        backup = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertEqual(backup['lua'].read_bytes(), original)
        with redirect_stdout(io.StringIO()):
            REFRESH.run_refresh(cfg)
            REFRESH.restore_previous_generation(cfg)
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), original)
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, self.t1)

    def test_lost_lock_path_during_generation_stops_publication(self):
        original = (self.cache_dir / 'spiderT.lua').read_bytes()
        real_validate = REFRESH.validate_staged_outputs
        lock = self.cache_dir / REFRESH.LOCK_FILENAME

        def replace_lock(stage_dir):
            lock.unlink()
            lock.touch()
            return real_validate(stage_dir)

        with patch.object(REFRESH, 'validate_staged_outputs', side_effect=replace_lock):
            with self.assertRaisesRegex(RuntimeError, 'lock'):
                REFRESH.run_refresh(self.make_config())
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), original)

    def test_backup_rotation_interruption_preserves_intact_previous_backup_and_fails_closed_on_tamper(self):
        # Establish Gen-0 (5.3, t0) as committed hidden backup and Gen-1 (5.4, t1) as live.
        t1_54 = self.t1 + 10_000_000_000
        seed_generation(
            self.cache_dir,
            lua_text='spiderT = { gen = 1, abi = "5.4" }\n',
            luac_map={'spiderT.luac_5.4': b'\x1bLua54-compiled-v1'},
            mtime_ns=t1_54,
        )
        gen1_lua = (self.cache_dir / 'spiderT.lua').read_bytes()
        gen1_luac54 = (self.cache_dir / 'spiderT.luac_5.4').read_bytes()

        t2 = t1_54 + 50_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2, abi = "5.4" }}\\n')
luac54.write_bytes(b'\\x1bLua54-compiled-v2')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )
        cfg = self.make_config()
        backup_root = self.cache_dir / REFRESH.BACKUP_DIR_NAME
        real_copy = REFRESH._atomic_copy_preserving_mtime
        real_replace = os.replace

        # Case 1: Interruption halfway through preparing the new backup generation (after spiderT.lua).
        def fail_during_backup_prepare(src, dst, mode=0o644):
            if Path(dst).parent.parent == backup_root and Path(dst).name == REFRESH.TIMESTAMP_FILENAME:
                raise OSError('simulated backup prepare failure')
            return real_copy(src, dst, mode=mode)

        with patch.object(REFRESH, '_atomic_copy_preserving_mtime', side_effect=fail_during_backup_prepare):
            with self.assertRaisesRegex(OSError, 'simulated backup prepare failure'):
                REFRESH.run_refresh(cfg)

        # Live stays Gen-1, backup pointer stays Gen-0, no partial gen-* dirs left behind.
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), gen1_lua)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.4').read_bytes(), gen1_luac54)
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, t1_54)
        self.assertEqual(REFRESH._load_verified_backup_generation(self.cache_dir)['gen_id'], self.gen0_backup_id)
        self.assertEqual(
            [p.name for p in backup_root.iterdir() if p.name.startswith(REFRESH.BACKUP_GEN_PREFIX)],
            [self.gen0_backup_id],
        )

        # Case 2: Interruption right on the atomic backup pointer swap.
        def fail_on_pointer_flip(src, dst):
            if Path(dst) == backup_root / REFRESH.BACKUP_POINTER_NAME:
                raise OSError('simulated backup pointer swap failure')
            return real_replace(src, dst)

        with patch.object(REFRESH.os, 'replace', side_effect=fail_on_pointer_flip):
            with self.assertRaisesRegex(OSError, 'simulated backup pointer swap failure'):
                REFRESH.run_refresh(cfg)

        # Live rolled back atomically to Gen-1; committed backup pointer STILL points to intact Gen-0.
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), gen1_lua)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.4').read_bytes(), gen1_luac54)
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, t1_54)
        self.assertEqual(REFRESH._load_verified_backup_generation(self.cache_dir)['gen_id'], self.gen0_backup_id)
        self.assertEqual(
            [p.name for p in backup_root.iterdir() if p.name.startswith(REFRESH.BACKUP_GEN_PREFIX)],
            [self.gen0_backup_id],
        )

        # NFS may report failure even when the server performed the rename.
        for name in (REFRESH.BACKUP_POINTER_NAME, REFRESH.BACKUP_IN_PROGRESS_NAME):
            def lose_reply(src, dst):
                real_replace(src, dst)
                if Path(dst) == backup_root / name and not getattr(lose_reply, 'raised', False):
                    lose_reply.raised = True
                    raise OSError('lost rename reply')

            with self.subTest(name=name), patch.object(REFRESH.os, 'replace', side_effect=lose_reply):
                with self.assertRaisesRegex(OSError, 'lost rename reply'):
                    REFRESH.run_refresh(cfg)
                self.assertEqual(REFRESH._load_verified_backup_generation(self.cache_dir)['gen_id'],
                                 self.gen0_backup_id)
                self.assertFalse((backup_root / REFRESH.BACKUP_IN_PROGRESS_NAME).exists())

        # Official rollback after interrupted backup rotation restores 100% consistent Gen-0 (never mixed).
        rb = REFRESH.restore_previous_generation(cfg)
        self.assertIn('gen = 0', (self.cache_dir / 'spiderT.lua').read_text(encoding='utf-8'))
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), b'\x1bLua53-compiled-v0')
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.4').exists())
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, self.t0)
        self.assertEqual(list(rb['luac'].keys()), ['spiderT.luac_5.3'])
        self.assertEqual(simulate_lmod_reader(self.cache_dir, '5.3'), ('luac', 'spiderT.luac_5.3', b'\x1bLua53-compiled-v0'))

        # Case 3: If committed backup directory is ever corrupted on disk, rollback fails closed
        # without touching live files.
        gen0_dir = backup_root / self.gen0_backup_id
        (gen0_dir / 'spiderT.luac_5.3').write_bytes(b'corrupted-bytes')
        with self.assertRaisesRegex(RuntimeError, 'Checksum mismatch'):
            REFRESH.restore_previous_generation(cfg)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), b'\x1bLua53-compiled-v0')

    def test_whole_generation_rollback_restores_all_files_and_system_txt_mtime(self):
        gen1_lua = (self.cache_dir / 'spiderT.lua').read_bytes()
        gen1_luac = (self.cache_dir / 'spiderT.luac_5.3').read_bytes()
        gen1_ts_ns = (self.cache_dir / 'system.txt').stat().st_mtime_ns

        t2 = 1_700_000_400_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2 }}\\n')
luac54.write_bytes(b'\\x1bLua54-v2')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )
        cfg = self.make_config()
        with redirect_stdout(io.StringIO()):
            REFRESH.run_refresh(cfg)
        self.assertTrue((self.cache_dir / 'spiderT.luac_5.4').is_file())
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.3').exists())

        rollback_receipt = REFRESH.restore_previous_generation(cfg)
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), gen1_lua)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), gen1_luac)
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.4').exists())
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, gen1_ts_ns)
        self.assertEqual(rollback_receipt['spider_lua_sha256'], REFRESH.sha256_file(self.cache_dir / 'spiderT.lua'))
        self.assertEqual(rollback_receipt['system_txt_mtime_ns'], gen1_ts_ns)
        self.assertEqual(list(rollback_receipt['luac'].keys()), ['spiderT.luac_5.3'])

    def test_abrupt_exit_after_live_commit_rolls_back_to_gen_b_not_gen_a(self):
        # Backup currently points to Gen-0 (A), live is Gen-1 (B); publish Gen-2 (C).
        gen1_lua = (self.cache_dir / 'spiderT.lua').read_bytes()
        gen1_luac = (self.cache_dir / 'spiderT.luac_5.3').read_bytes()
        gen1_ts_ns = (self.cache_dir / 'system.txt').stat().st_mtime_ns
        t2 = 1_700_000_450_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2 }}\\n')
luac54.write_bytes(b'\\x1bLua54-genC')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )

        # Simulate abrupt process death immediately after C's system.txt becomes live
        # (before post-commit stale-backup pruning runs).
        backup_root = self.cache_dir / REFRESH.BACKUP_DIR_NAME
        pointer_at_live_commit = {}
        real_replace = os.replace

        def observe_live_ts_commit(src, dst):
            res = real_replace(src, dst)
            if Path(dst) == self.cache_dir / REFRESH.TIMESTAMP_FILENAME:
                pointer_at_live_commit['gen_id'] = (
                    backup_root / REFRESH.BACKUP_POINTER_NAME
                ).read_text(encoding='utf-8').strip()
                pointer_at_live_commit['verified_lua'] = REFRESH._load_verified_backup_generation(
                    self.cache_dir
                )['lua'].read_bytes()
            return res

        cfg = self.make_config()
        with patch.object(REFRESH.os, 'replace', side_effect=observe_live_ts_commit), \
             patch.object(REFRESH, '_prune_stale_backup_generations', side_effect=SystemExit(137)):
            with self.assertRaises(SystemExit):
                REFRESH.run_refresh(cfg)

        # At the exact instant C became live, the active backup pointer ALREADY pointed to B (Gen-1),
        # never A (Gen-0), so official rollback restores B directly.
        self.assertNotEqual(pointer_at_live_commit['gen_id'], self.gen0_backup_id)
        self.assertEqual(pointer_at_live_commit['verified_lua'], gen1_lua)
        self.assertIn('gen = 2', (self.cache_dir / 'spiderT.lua').read_text(encoding='utf-8'))

        rb = REFRESH.restore_previous_generation(cfg)
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), gen1_lua)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), gen1_luac)
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.4').exists())
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, gen1_ts_ns)
        self.assertEqual(list(rb['luac'].keys()), ['spiderT.luac_5.3'])

    def test_mid_publish_crash_after_lua_then_direct_retry_preserves_intact_gen_b_for_rollback(self):
        # Prior backup holds Gen-0 (A), live holds complete Gen-1 (B: 5.3, t1).
        gen1_lua = (self.cache_dir / 'spiderT.lua').read_bytes()
        gen1_luac = (self.cache_dir / 'spiderT.luac_5.3').read_bytes()
        gen1_ts_ns = (self.cache_dir / 'system.txt').stat().st_mtime_ns
        t2 = self.t1 + 200_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2, phase = "crashed-C" }}\\n')
luac54.write_bytes(b'\\x1bLua54-genC')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )

        # Simulate a hard process death (os._exit(137), bypassing finally/except) immediately after
        # C's spiderT.lua replaces live spiderT.lua, leaving live half-written (C's .lua + B's
        # system.txt, no luac) while .sai-lmod-cache-backups/current holds intact B.
        crash_script = f"""
import importlib.util, os
from pathlib import Path
spec = importlib.util.spec_from_file_location('r', {str(REFRESH_PATH)!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
real_replace = os.replace
cache_dir = Path({str(self.cache_dir)!r})
def crash_after_lua(src, dst):
    res = real_replace(src, dst)
    if Path(dst) == cache_dir / 'spiderT.lua':
        os._exit(137)
    return res
mod.os.replace = crash_after_lua
cfg = mod.RefreshConfig(
    cache_dir=cache_dir,
    modulespath_file=Path({str(self.modulespath_file)!r}),
    module_roots=tuple(Path(p) for p in {[str(p) for p in self.module_roots]!r}),
    allowed_lmod_root=Path({str(self.lmod_root)!r}),
    cache_tool_candidates=(Path({str(self.tool_candidate)!r}), Path({str(self.tool_real)!r})),
    lock_timeout=5.0,
    tool_timeout=30.0,
)
mod.run_refresh(cfg)
"""
        crashed = subprocess.run(['python3', '-c', crash_script], text=True, capture_output=True)
        self.assertEqual(crashed.returncode, 137, crashed.stderr)

        backup_root = self.cache_dir / REFRESH.BACKUP_DIR_NAME
        in_progress = backup_root / REFRESH.BACKUP_IN_PROGRESS_NAME
        self.assertTrue(in_progress.is_file())
        self.assertIn('crashed-C', (self.cache_dir / 'spiderT.lua').read_text(encoding='utf-8'))
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, gen1_ts_ns)
        self.assertEqual(REFRESH._list_live_luac(self.cache_dir), [])
        gen_b_backup = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertEqual(gen_b_backup['lua'].read_bytes(), gen1_lua)
        self.assertEqual(gen_b_backup['luac'][0].read_bytes(), gen1_luac)

        # Operator retries refresh directly (publishing Gen-3 / retry-C) without manually rolling
        # back first: retry must NOT overwrite or prune intact B in current.
        t3 = t2 + 100_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 3, phase = "retry-C2" }}\\n')
luac54.write_bytes(b'\\x1bLua54-genC2')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t3}, {t3}))
""",
        )
        cfg = self.make_config()
        with redirect_stdout(io.StringIO()):
            retry_receipt = REFRESH.run_refresh(cfg)

        self.assertFalse(in_progress.exists())
        self.assertIn('retry-C2', (self.cache_dir / 'spiderT.lua').read_text(encoding='utf-8'))
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.4').read_bytes(), b'\x1bLua54-genC2')
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, t3)
        self.assertEqual(list(retry_receipt['luac'].keys()), ['spiderT.luac_5.4'])
        # Active backup pointer still holds intact B, and stale Gen-0 (A) was pruned cleanly.
        after_retry_backup = REFRESH._load_verified_backup_generation(self.cache_dir)
        self.assertEqual(after_retry_backup['gen_id'], gen_b_backup['gen_id'])
        self.assertEqual(
            [p.name for p in backup_root.iterdir() if p.name.startswith(REFRESH.BACKUP_GEN_PREFIX)],
            [gen_b_backup['gen_id']],
        )

        # Official rollback now restores EVERY file of intact B (exact lua, luac_5.3, system.txt).
        rb = REFRESH.restore_previous_generation(cfg)
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), gen1_lua)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), gen1_luac)
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.4').exists())
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, gen1_ts_ns)
        self.assertEqual(rb['spider_lua_sha256'], REFRESH.sha256_file(self.cache_dir / 'spiderT.lua'))
        self.assertEqual(rb['system_txt_mtime_ns'], gen1_ts_ns)
        self.assertEqual(list(rb['luac'].keys()), ['spiderT.luac_5.3'])
        self.assertEqual(simulate_lmod_reader(self.cache_dir, '5.3'), ('luac', 'spiderT.luac_5.3', gen1_luac))

    def test_mid_rollback_crash_then_direct_refresh_preserves_intact_gen_b_for_rollback(self):
        # Publish newer cross-second Gen-2 (C, t2, 5.4) over Gen-1 (B, t1, 5.3) so current -> B.
        gen1_lua = (self.cache_dir / 'spiderT.lua').read_bytes()
        gen1_luac = (self.cache_dir / 'spiderT.luac_5.3').read_bytes()
        gen1_ts_ns = (self.cache_dir / 'system.txt').stat().st_mtime_ns
        t2 = self.t1 + 300_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2, phase = "live-C" }}\\n')
luac54.write_bytes(b'\\x1bLua54-genC')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )
        cfg = self.make_config()
        with redirect_stdout(io.StringIO()):
            REFRESH.run_refresh(cfg)
        backup_root = self.cache_dir / REFRESH.BACKUP_DIR_NAME
        in_progress = backup_root / REFRESH.BACKUP_IN_PROGRESS_NAME
        gen_b_id = REFRESH._load_verified_backup_generation(self.cache_dir)['gen_id']

        # Simulate abrupt process exit (os._exit(137)) mid-rollback (C -> B) right after B's
        # system.txt has been placed and C's spiderT.luac_5.4 has been unlinked, before B's
        # spiderT.lua and spiderT.luac_5.3 are installed.
        crash_rollback_script = f"""
import importlib.util, os
from pathlib import Path
spec = importlib.util.spec_from_file_location('r', {str(REFRESH_PATH)!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
cache_dir = Path({str(self.cache_dir)!r})
real_unlink = Path.unlink
def crash_after_luac_unlink(path_obj, *args, **kwargs):
    res = real_unlink(path_obj, *args, **kwargs)
    if path_obj == cache_dir / 'spiderT.luac_5.4':
        os._exit(137)
    return res
Path.unlink = crash_after_luac_unlink
cfg = mod.RefreshConfig(
    cache_dir=cache_dir,
    modulespath_file=Path({str(self.modulespath_file)!r}),
    module_roots=tuple(Path(p) for p in {[str(p) for p in self.module_roots]!r}),
    allowed_lmod_root=Path({str(self.lmod_root)!r}),
    cache_tool_candidates=(Path({str(self.tool_candidate)!r}), Path({str(self.tool_real)!r})),
    lock_timeout=5.0,
    tool_timeout=30.0,
)
mod.restore_previous_generation(cfg)
"""
        crashed = subprocess.run(['python3', '-c', crash_rollback_script], text=True, capture_output=True)
        self.assertEqual(crashed.returncode, 137, crashed.stderr)

        # Live is half-restored (B's system.txt + C's spiderT.lua, no luac), .publish-in-progress
        # is present, and current still protects intact B.
        self.assertTrue(in_progress.is_file())
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, gen1_ts_ns)
        self.assertIn('live-C', (self.cache_dir / 'spiderT.lua').read_text(encoding='utf-8'))
        self.assertEqual(REFRESH._list_live_luac(self.cache_dir), [])

        # Directly running refresh must NOT snapshot the half-restored live directory or prune B.
        t3 = t2 + 100_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 3, phase = "fresh-D" }}\\n')
luac54.write_bytes(b'\\x1bLua54-genD')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t3}, {t3}))
""",
        )
        with redirect_stdout(io.StringIO()):
            REFRESH.run_refresh(cfg)

        self.assertFalse(in_progress.exists())
        self.assertIn('fresh-D', (self.cache_dir / 'spiderT.lua').read_text(encoding='utf-8'))
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.4').read_bytes(), b'\x1bLua54-genD')
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, t3)
        self.assertEqual(REFRESH._load_verified_backup_generation(self.cache_dir)['gen_id'], gen_b_id)

        # Official rollback now restores EVERY file of intact B byte-for-byte.
        rb = REFRESH.restore_previous_generation(cfg)
        self.assertFalse(in_progress.exists())
        self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), gen1_lua)
        self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), gen1_luac)
        self.assertFalse((self.cache_dir / 'spiderT.luac_5.4').exists())
        self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, gen1_ts_ns)
        self.assertEqual(rb['spider_lua_sha256'], REFRESH.sha256_file(self.cache_dir / 'spiderT.lua'))
        self.assertEqual(rb['system_txt_mtime_ns'], gen1_ts_ns)
        self.assertEqual(list(rb['luac'].keys()), ['spiderT.luac_5.3'])
        self.assertEqual(simulate_lmod_reader(self.cache_dir, '5.3'), ('luac', 'spiderT.luac_5.3', gen1_luac))

    def test_cross_second_rollback_writes_earlier_system_txt_first_so_lmod_never_skips_cache(self):
        # Publish newer cross-second Gen-2 (C, t2=400s, 5.4) over Gen-1 (B, t1=100s, 5.3).
        t2 = self.t1 + 300_000_000_000
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys
from pathlib import Path
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
lua = out_dir / 'spiderT.lua'
luac54 = out_dir / 'spiderT.luac_5.4'
lua.write_text('spiderT = {{ gen = 2 }}\\n')
luac54.write_bytes(b'\\x1bLua54-gen2')
for p in (ts_file, lua, luac54):
    os.utime(p, ns=({t2}, {t2}))
""",
        )
        cfg = self.make_config()
        with redirect_stdout(io.StringIO()):
            REFRESH.run_refresh(cfg)

        # Now roll back cross-second from C (t2) to older B (t1), probing Lmod's exact 4-candidate
        # Cache.lua reader for BOTH Lua 5.3 and Lua 5.4 after EVERY intermediate filesystem step.
        replace_order = []
        observed = []
        real_unlink = Path.unlink
        real_replace = os.replace

        def probe_rollback_unlink(path_obj, *args, **kwargs):
            res = real_unlink(path_obj, *args, **kwargs)
            if path_obj.parent == self.cache_dir:
                observed.append(('unlink:' + path_obj.name, '5.3', simulate_lmod_reader(self.cache_dir, '5.3')))
                observed.append(('unlink:' + path_obj.name, '5.4', simulate_lmod_reader(self.cache_dir, '5.4')))
            return res

        def probe_rollback_replace(src, dst):
            res = real_replace(src, dst)
            dst_path = Path(dst)
            if dst_path.parent == self.cache_dir:
                replace_order.append(dst_path.name)
                observed.append(('replace:' + dst_path.name, '5.3', simulate_lmod_reader(self.cache_dir, '5.3')))
                observed.append(('replace:' + dst_path.name, '5.4', simulate_lmod_reader(self.cache_dir, '5.4')))
            return res

        with patch.object(Path, 'unlink', autospec=True, side_effect=probe_rollback_unlink), \
             patch.object(REFRESH.os, 'replace', side_effect=probe_rollback_replace):
            REFRESH.restore_previous_generation(cfg)

        # Earlier system.txt MUST be written BEFORE older spiderT.lua and spiderT.luac_5.3.
        self.assertEqual(replace_order[0], REFRESH.TIMESTAMP_FILENAME)
        self.assertIn('spiderT.lua', replace_order[1:])
        self.assertIn('spiderT.luac_5.3', replace_order[1:])
        self.assertTrue(observed)
        for step_label, abi, (mode, picked_name, _) in observed:
            with self.subTest(step=step_label, abi=abi, picked=picked_name):
                self.assertIn(
                    mode,
                    ('lua', 'luac'),
                    f'Lmod Lua {abi} skipped system cache during rollback at {step_label}: {picked_name}',
                )

    def test_dual_writer_receipts_are_computed_under_lock_and_isolated(self):
        counter_file = self.root / 'writer-seq.txt'
        counter_file.write_text('0', encoding='utf-8')
        write_fake_cache_tool(
            self.tool_real,
            f"""
import sys, time
from pathlib import Path
seq_path = Path({str(counter_file)!r})
n = int(seq_path.read_text().strip()) + 1
seq_path.write_text(str(n))
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
time.sleep(0.05)
(out_dir / 'spiderT.lua').write_text('spiderT = {{ writer_gen = ' + str(n) + ' }}\\n')
(out_dir / 'spiderT.luac_5.3').write_bytes(('\\x1bLua53-writer-' + str(n)).encode())
""",
        )
        cfg = self.make_config(lock_timeout=5.0)
        real_cache_lock = REFRESH.cache_lock
        gen1_unlocked = threading.Event()
        gen2_finished = threading.Event()
        calls = {'count': 0}

        from contextlib import contextmanager

        @contextmanager
        def instrumented_lock(lock_path, *, timeout=REFRESH.DEFAULT_LOCK_TIMEOUT):
            with real_cache_lock(lock_path, timeout=timeout) as check_lock:
                calls['count'] += 1
                my_id = calls['count']
                yield check_lock
            if my_id == 1:
                # Immediately wake Writer 2 and wait until Writer 2 finishes overwriting live cache
                # BEFORE Writer 1 returns from run_refresh: if receipt were read after unlock,
                # Writer 1 would falsely observe Writer 2's hashes.
                gen1_unlocked.set()
                gen2_finished.wait(timeout=5.0)
            else:
                gen2_finished.set()

        def run_writer(idx):
            if idx == 2:
                gen1_unlocked.wait(timeout=5.0)
            with redirect_stdout(io.StringIO()):
                return REFRESH.run_refresh(cfg)

        with patch.object(REFRESH, 'cache_lock', side_effect=instrumented_lock):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(run_writer, 1)
                f2 = pool.submit(run_writer, 2)
                r1, r2 = f1.result(), f2.result()

        expected_lua_1 = REFRESH.hashlib.sha256(b'spiderT = { writer_gen = 1 }\n').hexdigest()
        expected_lua_2 = REFRESH.hashlib.sha256(b'spiderT = { writer_gen = 2 }\n').hexdigest()
        expected_luac_1 = REFRESH.hashlib.sha256(b'\x1bLua53-writer-1').hexdigest()
        expected_luac_2 = REFRESH.hashlib.sha256(b'\x1bLua53-writer-2').hexdigest()
        self.assertEqual(r1['spider_lua_sha256'], expected_lua_1)
        self.assertEqual(r1['luac']['spiderT.luac_5.3'], expected_luac_1)
        self.assertEqual(r2['spider_lua_sha256'], expected_lua_2)
        self.assertEqual(r2['luac']['spiderT.luac_5.3'], expected_luac_2)
        self.assertNotEqual(r1['spider_lua_sha256'], r2['spider_lua_sha256'])

    def test_failed_or_corrupt_generation_preserves_live_cache_unchanged(self):
        cfg = self.make_config()
        orig_lua = (self.cache_dir / 'spiderT.lua').read_bytes()
        orig_luac = (self.cache_dir / 'spiderT.luac_5.3').read_bytes()
        orig_backup = REFRESH._load_verified_backup_generation(self.cache_dir)
        orig_old = orig_backup['lua'].read_bytes()
        orig_ts_ns = (self.cache_dir / 'system.txt').stat().st_mtime_ns

        cases = [
            ('nonzero exit after partial write', """
from pathlib import Path; import sys
Path(sys.argv[2], 'spiderT.lua').write_text('half-written')
sys.stderr.write('simulated spider failure\\n')
sys.exit(1)
"""),
            ('empty spiderT.lua', """
from pathlib import Path; import sys
Path(sys.argv[4]).write_bytes(b'')
Path(sys.argv[2], 'spiderT.lua').write_bytes(b'')
"""),
            ('inverted timestamp order', """
from pathlib import Path; import os, sys
lua = Path(sys.argv[2], 'spiderT.lua')
ts = Path(sys.argv[4])
lua.write_text('spiderT = {}\\n')
ts.write_bytes(b'')
now = int(lua.stat().st_mtime_ns)
os.utime(ts, ns=(now + 5_000_000_000, now + 5_000_000_000))
"""),
        ]
        for label, body in cases:
            with self.subTest(case=label):
                write_fake_cache_tool(self.tool_real, body)
                with self.assertRaises(RuntimeError):
                    REFRESH.run_refresh(cfg)
                self.assertEqual((self.cache_dir / 'spiderT.lua').read_bytes(), orig_lua)
                self.assertEqual((self.cache_dir / 'spiderT.luac_5.3').read_bytes(), orig_luac)
                self.assertEqual(REFRESH._load_verified_backup_generation(self.cache_dir)['lua'].read_bytes(), orig_old)
                self.assertEqual((self.cache_dir / 'system.txt').stat().st_mtime_ns, orig_ts_ns)
                self.assertEqual([p for p in self.cache_dir.iterdir() if p.name.startswith(REFRESH.STAGE_PREFIX)], [])

    def test_concurrent_refreshes_serialize_without_overlap_and_respect_timeout(self):
        events_file = self.root / 'concurrency-events.log'
        write_fake_cache_tool(
            self.tool_real,
            f"""
import os, sys, time
from pathlib import Path
events = Path({str(events_file)!r})
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
t0 = time.monotonic()
with events.open('a') as f:
    f.write(f'START {{os.getpid()}} {{t0:.6f}}\\n')
ts_file.write_bytes(b'')
time.sleep(0.2)
(out_dir / 'spiderT.lua').write_text('spiderT = {{ pid = ' + str(os.getpid()) + ' }}\\n')
t1 = time.monotonic()
with events.open('a') as f:
    f.write(f'END {{os.getpid()}} {{t1:.6f}}\\n')
""",
        )
        cfg = self.make_config(lock_timeout=5.0)
        with ThreadPoolExecutor(max_workers=2) as pool, redirect_stdout(io.StringIO()):
            f1 = pool.submit(REFRESH.run_refresh, cfg)
            f2 = pool.submit(REFRESH.run_refresh, cfg)
            r1, r2 = f1.result(), f2.result()
        self.assertTrue(r1['spider_lua_sha256'])
        self.assertTrue(r2['spider_lua_sha256'])

        lines = [line.split()[0] for line in events_file.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(lines, ['START', 'END', 'START', 'END'])

        lock_path = self.cache_dir / REFRESH.LOCK_FILENAME
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(TimeoutError, 'Timed out waiting for shared Lmod cache lock'):
                REFRESH.run_refresh(self.make_config(lock_timeout=0.15))
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def test_modulespath_drift_root_squash_and_symlink_safety_checks(self):
        self.modulespath_file.write_text(
            '\n'.join(str(p) for p in self.module_roots[:4]) + '\n/tmp/personal\n',
            encoding='utf-8',
        )
        with self.assertRaisesRegex(ValueError, 'modulespath drift'):
            REFRESH.run_check(self.make_config())
        self.modulespath_file.write_text(
            '\n'.join(str(p) for p in self.module_roots) + '\n',
            encoding='utf-8',
        )

        outside_tool = self.root / 'outside-tool'
        write_fake_cache_tool(outside_tool, 'pass\n')
        escaped = self.lmod_root / 'escaped-tool'
        escaped.symlink_to(outside_tool)
        with self.assertRaisesRegex(ValueError, 'escapes trusted Lmod root'):
            REFRESH.run_check(self.make_config(cache_tool_candidates=(escaped,)))

        lock_link = self.cache_dir / REFRESH.LOCK_FILENAME
        lock_link.symlink_to(self.root / 'outside-lock')
        with self.assertRaisesRegex(ValueError, 'Refusing symlink cache file'):
            REFRESH.run_check(self.make_config())
        lock_link.unlink()

        if os.geteuid() != 0:
            with patch.object(os, 'geteuid', return_value=0), redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(PermissionError, 'NFS root_squash'):
                    REFRESH.run_check(self.make_config())

    def test_concurrent_reader_never_observes_partial_spider_cache(self):
        write_fake_cache_tool(
            self.tool_real,
            """
from pathlib import Path; import sys
out_dir, ts_file = Path(sys.argv[2]), Path(sys.argv[4])
ts_file.write_bytes(b'')
payload = 'spiderT = { marker = "GEN2", pad = "' + ('X' * 262144) + '" }\\n'
(out_dir / 'spiderT.lua').write_text(payload, encoding='utf-8')
""",
        )
        live_lua = self.cache_dir / 'spiderT.lua'
        gen1 = 'spiderT = { marker = "GEN1", pad = "' + ('A' * 262144) + '" }\n'
        live_lua.write_text(gen1, encoding='utf-8')
        live_lua.chmod(0o644)

        observed = []
        stop = False

        def reader():
            while not stop:
                observed.append(live_lua.read_text(encoding='utf-8'))

        with ThreadPoolExecutor(max_workers=1) as pool, redirect_stdout(io.StringIO()):
            fut = pool.submit(reader)
            try:
                REFRESH.run_refresh(self.make_config())
            finally:
                stop = True
            fut.result()

        self.assertTrue(observed)
        for sample in observed:
            self.assertTrue(sample.startswith('spiderT = { marker = "GEN'))
            self.assertTrue(sample.endswith('" }\n'))
            self.assertIn(len(sample), (len(gen1), len(live_lua.read_text(encoding='utf-8'))))

    def test_multi_host_configs_share_pinned_tool_and_site_config_loading(self):
        (self.lmod_root / 'release-b/libexec').mkdir(parents=True)
        host_a_mp = self.root / 'etc/lmod-host-a/.modulespath'
        host_b_mp = self.root / 'etc/lmod-host-b/.modulespath'
        for mp in (host_a_mp, host_b_mp):
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_text('\n'.join(str(p) for p in self.module_roots) + '\n', encoding='utf-8')

        cfg_a = self.make_config(modulespath_file=host_a_mp)
        cfg_b = self.make_config(modulespath_file=host_b_mp)
        with redirect_stdout(io.StringIO()):
            r_a = REFRESH.run_refresh(cfg_a)
            r_b = REFRESH.run_refresh(cfg_b)
        self.assertEqual(r_a['cache_tool'], r_b['cache_tool'])
        self.assertEqual(r_a['spider_lua_sha256'], r_b['spider_lua_sha256'])
        self.assertEqual(r_a['luac'], r_b['luac'])

        # Private site config loading & permission guard.
        cfg_dir = self.root / 'etc-private'
        cfg_dir.mkdir(mode=0o755)
        cfg_dir.chmod(0o755)
        cfg_file = cfg_dir / 'site.json'
        cfg_file.write_text(json.dumps({
            'cache_dir': str(self.cache_dir),
            'modulespath_file': str(self.modulespath_file),
            'module_roots': [str(p) for p in self.module_roots],
            'allowed_lmod_root': str(self.lmod_root),
            'cache_tool_candidates': [str(self.tool_candidate)],
        }), encoding='utf-8')
        cfg_file.chmod(0o644)
        loaded = REFRESH.load_site_config(cfg_file, require_root_owner=False)
        self.assertEqual(loaded.cache_dir, self.cache_dir)
        cfg_file.chmod(0o664)
        with self.assertRaisesRegex(ValueError, 'group/world-writable'):
            REFRESH.load_site_config(cfg_file, require_root_owner=False)

    def test_cli_rejects_arbitrary_arguments_and_options(self):
        for bad_args in (
            ['--cache-dir', '/tmp/x'],
            ['-d', '/tmp/x'],
            ['--refresh', '/tmp/x'],
            ['--check', '--refresh'],
            ['--help'],
            ['--'],
            [';id'],
        ):
            with self.subTest(args=bad_args):
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = REFRESH.main(bad_args)
                self.assertEqual(rc, 2)
                self.assertIn('Usage:', err.getvalue())
                res = subprocess.run(['bash', str(REFRESH_SH), *bad_args], text=True, capture_output=True)
                self.assertEqual(res.returncode, 2)


class RestrictedLmodCacheInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='sai-lmod-inst-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'rootfs'
        self.root.mkdir(mode=0o755)
        self.root.chmod(0o755)
        self.backup_dir = Path(self.temporary.name) / 'backups'

    def test_sudoers_generation_passes_real_visudo_and_rejects_broad_principals(self):
        for principals in (['maintainer1'], ['maintainer1', 'maintainer2'], ['%lmod-maintainers']):
            with self.subTest(principals=principals):
                text = INSTALL.render_sudoers(principals, runas_user='lmodcache')
                self.assertIn('env_reset, !setenv, !env_keep', text)
                self.assertIn('ALL=(lmodcache) NOPASSWD:', text)
                self.assertIn('/usr/local/libexec/sai-lmod-cache-refresh --check', text)
                self.assertIn('/usr/local/libexec/sai-lmod-cache-refresh --refresh', text)
                if shutil.which('/usr/sbin/visudo') or shutil.which('visudo'):
                    INSTALL.validate_sudoers_text(text)

        for bad in ('ALL', 'root', '%root', '%sudo', '%wheel', '%staff', 'maintainer1 ALL', 'a;b', ''):
            with self.subTest(bad_principal=bad), self.assertRaises(ValueError):
                INSTALL.render_sudoers([bad], runas_user='lmodcache')

        for bad_runas in ('root', 'ALL', '%lmodcache', 'lmodcache root', ''):
            with self.subTest(bad_runas=bad_runas), self.assertRaises(ValueError):
                INSTALL.render_sudoers(['maintainer1'], runas_user=bad_runas)

    def test_install_verify_and_emergency_remove_without_principal_or_visudo(self):
        if not (shutil.which('/usr/sbin/visudo') or shutil.which('visudo')):
            self.skipTest('visudo required for installer lifecycle test')

        out = io.StringIO()
        with redirect_stdout(out):
            INSTALL.run_action(
                'check',
                principals=['maintainer1', 'maintainer2'],
                runas_user='lmodcache',
                with_systemd=True,
                root=self.root,
            )
        self.assertIn('visudo validated', out.getvalue())
        self.assertFalse((self.root / INSTALL.HELPER_REL).exists())

        with redirect_stdout(io.StringIO()):
            INSTALL.run_action(
                'install',
                principals=['maintainer1', 'maintainer2'],
                runas_user='lmodcache',
                with_systemd=True,
                root=self.root,
                backup_dir=self.backup_dir,
            )

        helper = self.root / INSTALL.HELPER_REL
        wrapper = self.root / INSTALL.WRAPPER_REL
        sudoers = self.root / INSTALL.SUDOERS_REL
        unit = self.root / INSTALL.SYSTEMD_REL
        self.assertEqual(stat.S_IMODE(helper.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(wrapper.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(sudoers.stat().st_mode), 0o440)
        self.assertEqual(stat.S_IMODE(unit.stat().st_mode), 0o644)
        self.assertTrue(wrapper.read_text(encoding='utf-8').startswith('#!/usr/bin/bash\n'))
        self.assertIn('User=lmodcache\n', unit.read_text(encoding='utf-8'))
        self.assertIn('NoNewPrivileges=yes\n', unit.read_text(encoding='utf-8'))
        self.assertEqual(helper.read_bytes(), REFRESH_PATH.read_bytes())

        # Installed user wrapper rejects unauthorized arguments before invoking sudo.
        for bad in (['--refresh', '/tmp'], ['-d', '/tmp'], ['--evil']):
            res = subprocess.run(['bash', str(wrapper), *bad], text=True, capture_output=True)
            self.assertEqual(res.returncode, 2)
            self.assertIn('Usage:', res.stderr)

        # CLI verify via install.sh succeeds.
        cli = subprocess.run(
            [
                'bash', str(INSTALL_SH), '--verify',
                '--principal', 'maintainer1', '--principal', 'maintainer2',
                '--runas-user', 'lmodcache', '--with-systemd',
                '--root', str(self.root),
            ],
            text=True,
            capture_output=True,
        )
        self.assertEqual(cli.returncode, 0, cli.stderr)

        # Emergency --remove WITHOUT --principal, WITHOUT --runas-user, WITHOUT --with-systemd,
        # and with unavailable visudo MUST cleanly remove ALL 4 managed files including the unit.
        remove_cli = subprocess.run(
            [
                'bash', str(INSTALL_SH), '--remove',
                '--root', str(self.root),
                '--backup-dir', str(self.backup_dir),
                '--visudo', '/nonexistent/visudo',
            ],
            text=True,
            capture_output=True,
        )
        self.assertEqual(remove_cli.returncode, 0, remove_cli.stderr)
        self.assertIn('systemctl daemon-reload', remove_cli.stdout)
        for path in (helper, wrapper, sudoers, unit):
            self.assertFalse(path.exists(), f'expected {path} to be removed')
        self.assertEqual(len(list(self.backup_dir.glob('*.bak'))), 4)

        # Unmanaged systemd unit without managed header must be refused rather than silently deleted.
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text('[Unit]\nDescription=Custom unmanaged unit\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Refusing to remove unmanaged systemd unit'):
            INSTALL.run_action('remove', root=self.root, backup_dir=self.backup_dir)
        self.assertTrue(unit.exists())

    def test_parent_directory_permissions_and_root_ownership_boundaries(self):
        if not (shutil.which('/usr/sbin/visudo') or shutil.which('visudo')):
            self.skipTest('visudo required for installer security boundary test')

        # Group-writable or world-writable parent directory must be rejected across check/install/verify.
        libexec_dir = self.root / 'usr/local/libexec'
        libexec_dir.mkdir(parents=True, mode=0o755)
        for p in (self.root / 'usr', self.root / 'usr/local'):
            p.chmod(0o755)
        for bad_mode in (0o777, 0o775):
            libexec_dir.chmod(bad_mode)
            with self.subTest(bad_mode=oct(bad_mode)):
                for action in ('check', 'install', 'verify'):
                    with self.assertRaisesRegex(ValueError, 'group/world-writable parent directory'):
                        INSTALL.run_action(
                            action,
                            principals=['maintainer1'],
                            runas_user='lmodcache',
                            root=self.root,
                            backup_dir=self.backup_dir,
                        )

        # Fix parent mode to 0755 and install cleanly.
        libexec_dir.chmod(0o755)
        with redirect_stdout(io.StringIO()):
            INSTALL.run_action(
                'install',
                principals=['maintainer1'],
                runas_user='lmodcache',
                root=self.root,
                backup_dir=self.backup_dir,
            )

        # Verify catches writable parent introduced after install.
        libexec_dir.chmod(0o777)
        with self.assertRaisesRegex(ValueError, 'group/world-writable parent directory'):
            INSTALL.run_action(
                'verify',
                principals=['maintainer1'],
                runas_user='lmodcache',
                root=self.root,
            )
        libexec_dir.chmod(0o755)

        # Under euid==0, verify must fail on non-root target ownership, and install must NOT take
        # the unchanged fast path (must rewrite and fchown(0, 0)).
        helper = self.root / INSTALL.HELPER_REL
        real_stat_fn = Path.stat

        def fake_stat(self_path, *args, **kwargs):
            st = real_stat_fn(self_path, *args, **kwargs)
            m = MagicMock(wraps=st)
            m.st_mode = st.st_mode
            m.st_size = st.st_size
            m.st_mtime_ns = st.st_mtime_ns
            m.st_atime_ns = st.st_atime_ns
            if self_path == helper:
                m.st_uid = 1000
                m.st_gid = 1000
            else:
                m.st_uid = 0
                m.st_gid = 0
            return m

        with patch.object(INSTALL.os, 'geteuid', return_value=0), patch.object(Path, 'stat', fake_stat):
            with self.assertRaisesRegex(ValueError, 'ownership mismatch'):
                INSTALL.run_action(
                    'verify',
                    principals=['maintainer1'],
                    runas_user='lmodcache',
                    root=self.root,
                )

            fchown_calls = []

            def record_fchown(fd, uid, gid):
                fchown_calls.append((uid, gid))

            # Run install with helper appearing non-root-owned until rewritten.
            rewritten = {'done': False}

            def dynamic_stat(self_path, *args, **kwargs):
                st = real_stat_fn(self_path, *args, **kwargs)
                m = MagicMock(wraps=st)
                m.st_mode = st.st_mode
                m.st_size = st.st_size
                m.st_mtime_ns = st.st_mtime_ns
                m.st_atime_ns = st.st_atime_ns
                if self_path == helper and not rewritten['done']:
                    m.st_uid = 1000
                    m.st_gid = 1000
                else:
                    m.st_uid = 0
                    m.st_gid = 0
                return m

            real_replace = os.replace

            def mark_rewritten(src, dst):
                if Path(dst) == helper:
                    rewritten['done'] = True
                return real_replace(src, dst)

            with (
                patch.object(Path, 'stat', dynamic_stat),
                patch.object(INSTALL.os, 'fchown', side_effect=record_fchown),
                patch.object(INSTALL.os, 'replace', side_effect=mark_rewritten),
                redirect_stdout(io.StringIO()),
            ):
                INSTALL.run_action(
                    'install',
                    principals=['maintainer1'],
                    runas_user='lmodcache',
                    root=self.root,
                    backup_dir=self.root.parent / 'owner-fix-backups',
                )
            self.assertTrue(rewritten['done'])
            self.assertIn((0, 0), fchown_calls)

        # Backup conflict check: existing backup with different bytes must raise ValueError.
        conflict_bak_dir = self.root.parent / 'conflict-backups'
        conflict_bak_dir.mkdir(mode=0o700)
        raw = helper.read_bytes()
        rel = str(helper.relative_to(self.root)).replace('/', '__')
        bad_bak = conflict_bak_dir / f'{rel}.{INSTALL.sha256_bytes(raw)[:16]}.bak'
        bad_bak.write_bytes(b'tampered-backup-bytes')
        with self.assertRaisesRegex(ValueError, 'Conflicting backup file already exists'):
            INSTALL._backup_existing(conflict_bak_dir, self.root, helper)


if __name__ == '__main__':
    unittest.main()
