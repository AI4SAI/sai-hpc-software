#!/usr/bin/env bash
set -euo pipefail
prefix=${1:?installation prefix required}
work=${2:?new writable test directory required}
mkdir "$work"
export PATH="$prefix/bin:/usr/bin:/bin"
export LEAN_NUM_THREADS=4
unset LEAN_PATH LEAN_SRC_PATH ELAN_TOOLCHAIN LD_PRELOAD LD_LIBRARY_PATH
export XDG_CACHE_HOME="$work/cache" TMPDIR="$work/tmp"
mkdir -p "$XDG_CACHE_HOME" "$TMPDIR"
python3 - "$prefix" <<'PY_PERMISSIONS'
import pathlib, sys
root = pathlib.Path(sys.argv[1])
for path in [root, *root.rglob('*')]:
    if path.is_symlink():
        continue
    mode = path.stat().st_mode
    required = 0o555 if path.is_dir() or mode & 0o111 else 0o444
    if mode & required != required or mode & 0o022:
        raise RuntimeError('Installation permissions prevent safe sharing: ' + str(path))
PY_PERMISSIONS
lean --version | tee "$work/version.txt"
grep -F '4.36.0' "$work/version.txt"
lake --version > "$work/lake-version.txt"
cat > "$work/Basic.lean" <<'EOF'
theorem add_zero (n : Nat) : n + 0 = n := by simp
example : List.reverse [1, 2, 3] = [3, 2, 1] := by decide
#eval (List.range 100).foldl (· + ·) 0
EOF
lean -j4 "$work/Basic.lean" > "$work/basic.log"
grep -Fx '4950' "$work/basic.log"
printf 'example : (1 : Nat) = 2 := by rfl\n' > "$work/Invalid.lean"
if lean -j2 "$work/Invalid.lean" > "$work/rejected.log" 2>&1; then
  echo 'Incorrect proof was accepted' >&2; exit 1
fi
mkdir "$work/program"
cd "$work/program"
lake init saihello exe > "$work/lake-init.log" 2>&1
printf 'def main : IO Unit := IO.println s!"sum={(List.range 100).foldl (· + ·) 0}"\n' > Main.lean
lake build > "$work/lake-build.log" 2>&1
.lake/build/bin/saihello > "$work/program.log"
grep -Fx 'sum=4950' "$work/program.log"
"$prefix/bin/lean-mathlib-new" "$work/math-project" > "$work/new-project.log"
cd "$work/math-project"
lake build > "$work/mathlib-build.log" 2>&1
lake env lean -j4 Proofs.lean > "$work/mathlib-proof.log" 2>&1
test -f .lake/build/lib/lean/Proofs.olean
printf 'PASS\n' > "$work/PASS"
