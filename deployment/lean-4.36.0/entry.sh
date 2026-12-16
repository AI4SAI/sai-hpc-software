#!/usr/bin/env bash
set -euo pipefail
umask 022
prefix=/opt/apps/lean/4.36.0/DSPRHBM
export PATH=/usr/bin:/bin
export TMPDIR=/workspace/tmp
mkdir -p "$TMPDIR"
case "${1:?phase}" in
install)
  test ! -e "$prefix"
  mkdir -p "$prefix/share"
  cd /input/fixed
  sha256sum -c SHA256SUMS
  tar --zstd -xf lean-4.36.0-linux.tar.zst --strip-components=1 -C "$prefix"
  mkdir "$prefix/share/mathlib"
  tar --zstd -xf mathlib-4.36.0-offline.tar.zst -C "$prefix/share/mathlib"
  install -m 755 /recipe/new-project.py "$prefix/bin/lean-mathlib-new"
  mkdir -p "$prefix/share/sai"
  cp /input/fixed/provenance.json "$prefix/share/sai/inputs.json"
  chmod -R a+rX,go-w "$prefix"
  lscpu -J > /results/cpu.json
  bash /recipe/verify.sh "$prefix" /workspace/build-test
  cp -a /workspace/build-test /results/build-test
  python3 /recipe/inventory.py "$prefix" /results/payload.json
  python3 /control/cp2k_overlay_sync.py build
  ;;
pack)
  bash /control/create_rootfs.sh /workspace/export
  mkdir -p "/workspace/export$(dirname "$prefix")"
  cp -a "$prefix" "/workspace/export$prefix"
  mksquashfs /workspace/export /workspace/final.squashfs -noappend -all-root -no-xattrs -processors 8 -comp zstd -Xcompression-level 3 > /results/squashfs.log
  python3 /control/cp2k_overlay_sync.py export
  ;;
*) exit 2;;
esac
