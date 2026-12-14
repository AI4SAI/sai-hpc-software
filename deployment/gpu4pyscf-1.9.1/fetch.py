"""Fetch the exact archives used for the offline build, checking cached files too."""
import hashlib
from pathlib import Path
import shutil
import sys
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

recipe = Path(__file__).resolve().parent
dest = Path(sys.argv[1])
dest.mkdir(exist_ok=True)
urls = dict(line.split() for line in (recipe / "sources.txt").read_text().splitlines())
for lock in ("source.sha256", "inputs.sha256"):
    for line in (recipe / lock).read_text().splitlines():
        digest, name = line.split()
        target = dest / name
        print(name, flush=True)
        if target.exists():
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError(name)
            continue
        with NamedTemporaryFile(dir=dest) as tmp:
            with urlopen(urls[name], timeout=120) as source:
                shutil.copyfileobj(source, tmp)
            tmp.seek(0)
            if hashlib.file_digest(tmp, "sha256").hexdigest() != digest:
                raise ValueError(name)
            target.hardlink_to(tmp.name)
