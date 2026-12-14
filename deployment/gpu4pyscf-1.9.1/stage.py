"""Assemble an offline, relocatable Python tree. No pip, editable installs or venv."""
from pathlib import Path
import shutil
import sys
import zipfile

recipe = Path(__file__).resolve().parent
inputs, build, dest = map(Path, sys.argv[1:])
python = dest / "python"
share = dest / "share/sai"
for sub in (python, share, dest / "bin"):
    sub.mkdir(parents=True)
for row in (recipe / "inputs.sha256").read_text().splitlines():
    name = row.split()[1]
    if not name.endswith(".whl"):
        continue
    with zipfile.ZipFile(inputs / name) as archive:
        for info in archive.infolist():
            path = Path(info.filename)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(path)
            if info.is_dir() or {"tests", "test", "__pycache__"}.intersection(path.parts):
                continue
            if path.parts[0].endswith(".data"):
                # Wheel scripts and development headers are not interpreter packages.
                if path.parts[1] not in ("purelib", "platlib"):
                    continue
                path = Path(*path.parts[2:])
            if path.name in ("libcutensorMg.so.2", "RECORD") or path.suffix in (".pyc", ".a"):
                continue
            target = python / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("xb") as out:
                shutil.copyfileobj(source, out, length=1024 * 1024)

source = build / "source"
for path in (source / "gpu4pyscf").rglob("*"):
    rel = path.relative_to(source)
    if {"test", "tests"}.intersection(rel.parts):
        continue
    if path.suffix in (".dat", ".py") or (path.parent == source / "gpu4pyscf/lib"
                                         and path.suffix == ".so"):
        target = python / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
geo = Path("geometric-1.1")
shutil.copytree(geo / "geometric", python / "geometric",
                ignore=shutil.ignore_patterns("tests", "data"))
shutil.copyfile(geo / "PKG-INFO", python / "geometric-1.1.egg-info")
shutil.copyfile(geo / "LICENSE", share / "LICENSE.geometric")
shutil.copyfile(source / "LICENSE", share / "LICENSE.gpu4pyscf")
shutil.copyfile(source / "gpu4pyscf/lib/libxc_prune.patch", share / "libxc_prune.patch")
shutil.copyfile(inputs / "COPYING.libxc", share / "COPYING.libxc")
for name in ("source.sha256", "inputs.sha256", "water.py", "NOTICE"):
    shutil.copyfile(recipe / name, share / name)
(share / "empty.py").touch()
launcher = dest / "bin/gpu4pyscf-python"
shutil.copyfile(recipe / launcher.name, launcher)
for path in [dest, *dest.rglob("*")]:
    if path.is_symlink() or not (path.is_file() or path.is_dir()):
        raise ValueError(path)
    path.chmod(0o755 if path.is_dir() or path == launcher else 0o644)
