# Frozen CP2K regression packaging fixtures

These small archives contain the original harness, matcher definitions/classes,
two suppression files, the nine selected inputs, four `TEST_FILES.toml` tables,
and `QS/sample_xyz/SI_8.xyz`. They contain no CP2K binary or generated scientific
output. Source: https://github.com/cp2k/cp2k (GPL-2.0-or-later).

| Archive | Full CP2K commit | Archive SHA-256 |
| --- | --- | --- |
| `cp2k-regtest-6b9d895f2f6e.tar.gz` | `6b9d895f2f6e0c50eabf8a56b6c48b2a882f968f` | `0ac93dbf4ccc4c1c934e9616a7d209bd6fbb3b0c52f83ae24eea479e06adf3c7` |
| `cp2k-regtest-3d5d2e53f790.tar.gz` | `3d5d2e53f790f2bb141e53f5828b042784dd6017` | `4e54744b0c8e60a9268444ea7cb96149709d8300ecee2483e7509e20b99b99fa` |

Every downloaded file was checked against the Git blob hash from the pinned
upstream tree. Archives use sorted paths, zero timestamps, UID/GID zero,
mode 0644, and gzip mtime zero. The older tree imports `matchers.py`; the newer
tree loads `matchers.toml`. Both require `matcher_classes.py`.

`test_cp2k_regtest_packaging.py` prepares both real suites and starts each
packaged harness with Python `-E -S --help`, without site packages, CP2K, MPI,
or Slurm. It also checks missing imports, matcher data and coordinates, follows
a transitive helper, and preserves all selected upstream references/tolerances.
This checks packaging and startup, not scientific GPU acceptance.

The tester uses Python 3.11+ (`tomllib` and `typing` from the standard library).
The SAI container records its actual interpreter and TOML module in
`results/harness-runtime.json`. The upstream fallback imports for older Python
versions do not require installing pip, toml or typing_extensions here.
