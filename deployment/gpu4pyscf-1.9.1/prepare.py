"""Make a fresh, unqualified admin directory from the current pack job."""
import json
from pathlib import Path
import re
import shutil
import sys

from install import MODULE, MANIFEST, SIF, digest, require

build, pack, path = sys.argv[1:]
recipe = Path(__file__).resolve().parent
out = Path(path)
listing = Path("sif.txt").read_text()
offset, = re.findall(r"\|\s*(\d+)-\d+\s*\|FS \(Squashfs/\*System/amd64\)", listing)
checksums = {name: checksum for checksum, name in
             (line.split() for line in Path("artifact.sha256").read_text().splitlines())}
require(set(checksums) == {SIF.name, MANIFEST.name}, "unexpected package inventory")
out.mkdir()
for name, checksum in checksums.items():
    target = out / name
    shutil.copyfile(name, target)
    require(digest(target) == checksum, name)
for name in (MODULE.name, "install.py", "install.sh", "qualify.py"):
    shutil.copyfile(recipe / name, out / name)
checksums[MODULE.name] = digest(out / MODULE.name)
release = dict(version="1.9.1", commit="816ed50187c30934073d601dea1b546cd6d6d27c",
               build=int(build), pack=int(pack), offset=int(offset), sha256=checksums,
               files=len((out / MANIFEST.name).read_text().splitlines()), accepted={})
(out / "release.json").write_text(json.dumps(release, indent=2) + "\n")
