#!/usr/bin/env python3
"""Publish an optional site NCCL module for native DeePMD-kit 3.2.0."""
import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "controller"))
from native_module import tcl
from source_cache import checksum


def has_nccl_soname(library):
    dynamic = subprocess.run(["readelf", "-d", str(library)], env=dict(os.environ, LC_ALL="C"),
                             text=True, capture_output=True, check=True).stdout
    return bool(re.search(r"\(SONAME\).*\[libnccl\.so\.2\]", dynamic))


def verify_library(library, expected):
    if not library.is_file() or checksum(library) != expected:
        raise ValueError("site NCCL library is missing or its SHA-256 changed")
    if not has_nccl_soname(library):
        raise ValueError("expected a shared library with SONAME libnccl.so.2")


def render(library, expected):
    if (not library.is_absolute() or ".." in library.parts or
            not re.fullmatch(r"/[A-Za-z0-9_+./-]+/libnccl\.so\.2", str(library))):
        raise ValueError("supply an absolute site library path ending in libnccl.so.2")
    if not re.fullmatch("[a-f0-9]{64}", expected):
        raise ValueError("supply the reviewed lowercase SHA-256")
    return ("""#%Module1.0
module-whatis "Site NCCL for native DeePMD-kit 3.2.0"
prereq deepmd-kit/3.2.0
set nccl_library """ + tcl(str(library)) + """
set nccl_sha256 """ + expected + r"""
if {[module-info mode load]} {
    if {![file isfile $nccl_library] || ![file readable $nccl_library]} {
        error "Site NCCL is unavailable"
    }
    if {[lindex [exec sha256sum -- $nccl_library] 0] ne $nccl_sha256} {
        error "Site NCCL no longer matches the approved SHA-256"
    }
    if {[info exists env(LD_PRELOAD)]} {
        foreach entry [split $env(LD_PRELOAD) ": "] {
            if {[regexp {^libnccl\.so(\.|$)} [file tail $entry]]} {
                error "Unload the existing NCCL preload first"
            }
        }
    }
}
prepend-path LD_PRELOAD $nccl_library
""").encode()


def manage(mode, root, library, expected):
    target = root / "deepmd-site-nccl" / "3.2.0"
    if not root.is_dir() or target.parent.resolve() != target.parent:
        raise ValueError("use an existing absolute module root without redirected parents")
    content = render(library, expected)
    if mode != "rollback":
        if not (root / "deepmd-kit" / "3.2.0").is_file():
            raise ValueError("missing native deepmd-kit/3.2.0")
        verify_library(library, expected)

    if os.path.lexists(target):
        info = target.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                target.read_bytes() != content or stat.S_IMODE(info.st_mode) != 0o644):
            raise ValueError("existing companion module differs from this configuration")
        if mode == "rollback":
            target.unlink()
            return "removed"
        return "verified"
    if mode == "verify":
        raise ValueError("missing companion module")
    if mode == "rollback":
        return "already absent"
    if mode == "check":
        return "ready to install"

    try:
        target.parent.mkdir()
    except FileExistsError:
        if target.parent.is_symlink() or not target.parent.is_dir():
            raise ValueError("expected a module directory")
    else:
        target.parent.chmod(0o755)
    # Same-filesystem hard link publishes a complete module without replacing another writer.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".stage-") as stage:
        stage.write(content)
        stage.flush()
        os.fchmod(stage.fileno(), 0o644)
        os.fsync(stage.fileno())
        os.link(stage.name, target)
    return "installed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module-root", required=True, type=Path)
    parser.add_argument("--library", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    modes = parser.add_mutually_exclusive_group()
    for mode in ("check", "install", "verify", "rollback"):
        modes.add_argument("--" + mode, dest="mode", action="store_const", const=mode)
    parser.set_defaults(mode="check")
    args = parser.parse_args()
    try:
        print("deepmd-site-nccl/3.2.0", manage(args.mode, args.module_root, args.library, args.sha256))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
