"""Inspect, extract or verify the single native payload. Never invoke the payload as admin."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
PREFIX = Path("/opt/apps/gpu4pyscf/1.9.1")
MODULE = Path("/opt/modules/modulefiles/apps/gpu4pyscf/1.9.1.lua")
SIF = HERE / "gpu4pyscf.sif"
MANIFEST = HERE / "files.sha256"
PARTITIONS = {"4V100", "16V100", "8V100V0", "8A100M40", "8A100M80"}
SITE_FILES = ("/opt/apps/conda_env/byteqc/main/bin/python3.11",
              "/opt/devtools/nvidia/cuda-12.6.3/lib64/libcudart.so.12")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise SystemExit(f"Check failed: {message}")


def verify_tree(path, files):
    seen = set()
    for entry in [path, *path.rglob("*")]:
        mode = entry.lstat().st_mode
        name = entry.relative_to(path).as_posix()
        if stat.S_ISDIR(mode):
            require(stat.S_IMODE(mode) == 0o755, entry)
            continue
        require(stat.S_ISREG(mode) and name in files, entry)
        expected = 0o755 if name == "bin/gpu4pyscf-python" else 0o644
        require(stat.S_IMODE(mode) == expected and digest(entry) == files[name], entry)
        seen.add(name)
    require(seen == files.keys(), "missing installed files")


def check_parent(path):
    for item in [*reversed(path.parents), path]:
        require(not item.is_symlink(), item)
        if item.exists() and item != path:
            require(item.is_dir(), item)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "install", "verify"))
    parser.add_argument("--root", default="/", type=Path,
                        help="absolute staging root above opt; defaults to public layout")
    args = parser.parse_args()
    root = args.root
    require(root.is_absolute() and ".." not in root.parts and root.resolve() == root, root)
    prefix = root / PREFIX.relative_to("/")
    module = root / MODULE.relative_to("/")
    check_parent(prefix)
    check_parent(module)
    require((HERE / "release.json").is_file(), "run from the prepared admin directory")
    lock = json.loads((HERE / "release.json").read_text())
    if root == Path("/") and args.action == "install":
        require(set(lock["accepted"]) == PARTITIONS, "five partition acceptance required")
    for path in (MANIFEST, HERE / MODULE.name, SIF):
        require(not path.is_symlink() and path.is_file(), path)
        if path != SIF or args.action != "verify":
            require(digest(path) == lock["sha256"][path.name], path)
    files = {}
    for line in MANIFEST.read_text().splitlines():
        checksum, path = line.split("  ./", 1)
        require(re.fullmatch("[a-f0-9]{64}", checksum) and path not in files, line)
        require(not Path(path).is_absolute() and ".." not in Path(path).parts, path)
        files[path] = checksum
    require(len(files) == lock["files"] and "bin/gpu4pyscf-python" in files, MANIFEST)

    template = (HERE / MODULE.name).read_text()
    require(re.fullmatch(r"[/A-Za-z0-9_.+-]+", str(root)), "unsafe staging path")
    module_bytes = template.replace(str(PREFIX), str(prefix)).encode()
    if prefix.exists():
        verify_tree(prefix, files)
    if module.exists():
        require(module.is_file() and module.read_bytes() == module_bytes and
                stat.S_IMODE(module.stat().st_mode) == 0o644, module)
    require(not module.exists() or prefix.exists(), "module without payload")
    for external in SITE_FILES:
        require(Path(external).is_file(), external)
    if args.action == "install":
        os.umask(0o022)
        prefix.parent.mkdir(parents=True, exist_ok=True)
        module.parent.mkdir(parents=True, exist_ok=True)
        if not prefix.exists():
            with tempfile.TemporaryDirectory(dir=prefix.parent) as tmp:
                target = Path(tmp) / "image"
                subprocess.run(["/usr/bin/unsquashfs", "-processors", "2", "-no-xattrs",
                                "-no-progress", "-o", str(lock["offset"]), "-d", str(target),
                                str(SIF), str(PREFIX.relative_to("/"))], check=True)
                extracted = target / PREFIX.relative_to("/")
                check_parent(extracted)
                verify_tree(extracted, files)
                require(not os.path.lexists(prefix), prefix)
                extracted.rename(prefix)
        if not module.exists():
            with tempfile.TemporaryDirectory(dir=module.parent) as tmp:
                stage = Path(tmp) / MODULE.name
                stage.write_bytes(module_bytes)
                os.link(stage, module)
    if args.action != "check":
        require(prefix.is_dir() and module.is_file(), "missing installation")
    print(args.action, "PASS", prefix, module, len(files), lock["sha256"][MANIFEST.name])


if __name__ == "__main__":
    main()
