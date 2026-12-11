# Restricted Shared Lmod Cache Refresh

This directory provides a least-privilege, cross-host locked, whole-generation atomic
shared Lmod spider cache refresher (`refresh.py`) and login-host installer (`install.py`).
Authorized software maintainers can refresh the shared module cache from any configured
login host without receiving `root` privileges or joining the cache owner's Unix group.

## Architecture and Security Properties

1. **Non-root NFSv4 `root_squash` compatibility**: Shared `/opt/modules/lmod/cache` trees
   on NFSv4 with `root_squash` reject writes from `root` on login hosts. The refresher
   executes strictly as the designated non-root cache-owner account (`--runas-user`), and
   explicitly refuses `root` execution against a non-root-owned cache directory.
2. **Zero argument or environment injection surface**: The installed helper
   `/usr/local/libexec/sai-lmod-cache-refresh` (`root:root`, `0755`) starts with
   `#!/usr/bin/python3 -IB`, accepts **only** `--check` or `--refresh`, rejects any path
   or extra arguments with exit code `2`, and builds a clean minimal environment from
   scratch (fixed `PATH`, `LMOD_IGNORE_CACHE=yes`, private `TMPDIR`, stripping `BASH_ENV`,
   `LD_PRELOAD`, `LUA_PATH`, `MODULEPATH`, `LMOD_RC`, etc.). Site-specific paths remain in
   the default layout or an optional root-owned private `/etc/sai-lmod-cache-refresh.json`.
3. **Minimal `sudoers.d` delegation and strict privilege boundary**:
   `/etc/sudoers.d/20-sai-lmod-cache-refresh` (`root:root`, `0440`, pre-validated with
   `visudo -cf`) sets `env_reset, !setenv, !env_keep, secure_path, umask=0022, use_pty`
   and grants only `--check` and `--refresh` as `<cache_owner>`. Broad principals (`ALL`,
   `root`, `%sudo`, `%wheel`, `%staff`) and `Runas=root` are rejected. Both `--install`
   and `--verify` enforce non-symlink, non-group/world-writable, root-owned parent
   directories and `root:root` target ownership when running as `root`.
4. **Cross-host locking and whole-generation atomic publication**:
   - Acquires an exclusive `fcntl.flock` lock on `<cache_dir>/.refresh.lock` (`O_NOFOLLOW`)
     to serialize concurrent refreshes across processes and NFSv4 login hosts.
   - Stages generation inside a private same-filesystem `.refresh-stage-*` (`0700`)
     directory using the pinned shared Lmod symlink
     `/opt/modules/lmod/lmod/libexec/update_lmod_system_cache_files` (after verifying
     `/etc/lmod/.modulespath` parity so heterogeneous login hosts emit identical caches).
   - Prepares a complete, manifest-verified backup of the prior generation inside the
     private hidden directory `<cache_dir>/.sai-lmod-cache-backups/gen-<id>/` (completely
     outside Lmod `Cache.lua`'s top-level `spiderT*.luac_*` / `spiderT*.lua` scan range)
     plus a pre-fsynced temporary pointer file before touching live files or the active
     backup pointer.
   - Purges any legacy top-level `spiderT.old.*` / `system.old.txt` files first, then
     removes prior live `spiderT.luac_*` files before replacing `spiderT.lua`, new
     `spiderT.luac_*`, and `system.txt`, preventing stale or grandparent bytecode from
     shadowing `spiderT.lua` across seconds, within the same integer second, or during
     same-ABI updates.
   - Flips the active backup pointer (`.sai-lmod-cache-backups/current`) and writes a
     locked `.sai-lmod-cache-backups/.publish-in-progress` marker before touching live files,
     clearing the marker and pruning superseded backup directories only after the new live
     generation is completely committed and fsynced. If a process crashes mid-publish and an
     operator retries `--refresh` directly, the refresher detects `.publish-in-progress` and
     preserves the intact backup generation at `current` rather than overwriting it with
     half-written live files.
   - During a cross-second rollback to an earlier generation, the earlier `system.txt` is
     written before `spiderT.lua` and `spiderT.luac_*` so new readers see valid timestamps. An
     in-flight Lmod query that already read the newer `system.txt` before rollback started
     may fall back to scanning the module tree once; subsequent queries immediately use the
     restored system cache.
   - Computes the publication receipt while still holding the exclusive write lock.

## Deployment on Login Hosts

Run identically on each login host as `root` (replacing `<maintainer_user>`,
`%<maintainer_group>`, and `<cache_owner>` with site-approved accounts):

```bash
# 1. Read-only preflight and visudo validation
sudo bash deployment/lmod-cache/install.sh --check \
  --principal <maintainer_user> --runas-user <cache_owner>

# 2. Atomic install (helper, user wrapper, sudoers)
sudo bash deployment/lmod-cache/install.sh --install \
  --principal <maintainer_user> --runas-user <cache_owner>

# 3. Verify files, modes, parent directories, and root:root ownership
sudo bash deployment/lmod-cache/install.sh --verify \
  --principal <maintainer_user> --runas-user <cache_owner>
```

To delegate to a Unix/directory group, pass `--principal %<maintainer_group>`. To install
an optional manual oneshot `systemd` unit (no timer enabled), add `--with-systemd`. Sites
with custom module or Lmod paths can pass `--cache-dir`, `--modulespath-file`,
`--module-root`, `--lmod-root`, or `--cache-tool` to write a root-owned private
`/etc/sai-lmod-cache-refresh.json`.

## Maintainer Usage and Verification

```bash
# Read-only check of shared cache status and modulespath parity
sai-refresh-lmod-cache --check

# Refresh the shared Lmod spider cache
sai-refresh-lmod-cache --refresh
```

Expected access-control checks:

- Authorized maintainers passing extra arguments (`sai-refresh-lmod-cache --refresh /tmp`)
  receive exit code `2`.
- Unauthorized users invoking `sai-refresh-lmod-cache --refresh` are denied by `sudo -n`.
- Authorized maintainers attempting `sudo -n -u <cache_owner> /bin/bash` or
  `sudo -n -u root /usr/local/libexec/sai-lmod-cache-refresh --refresh` are denied.

## Emergency Rollback / Uninstall

`--remove` revokes sudoers first, does not require `--principal`, `--runas-user`, or
`visudo`, and automatically removes any managed systemd unit or private site config
(saving backups before removal):

```bash
sudo bash deployment/lmod-cache/install.sh --remove
```

Direct execution as the cache owner remains available via:

```bash
bash deployment/lmod-cache/refresh.sh --check
bash deployment/lmod-cache/refresh.sh --refresh
```
