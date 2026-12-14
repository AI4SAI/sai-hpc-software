"""Fail closed on build flags, missing real code, or unresolved native dependencies."""
import json
from pathlib import Path
import re
import subprocess
import sys

build, prefix = map(Path, sys.argv[1:])
commands = json.loads((build / "build/compile_commands.json").read_text())
cuda = 0
for item in commands:
    line = item["command"]
    if "-march=x86-64" not in line or re.search(r"native|avx512", line, re.I):
        raise ValueError(line)
    if item["file"].endswith(".cu"):
        cuda += 1
        if set(re.findall(r"code=\[(.*?)\]", line)) != {"sm_70", "sm_80"}:
            raise ValueError(line)
if not cuda:
    raise ValueError("no CUDA commands")
print("Compile commands:", len(commands), "CUDA:", cuda, flush=True)
lib = prefix / "python/gpu4pyscf/lib"
expected = {"cupy_helper", "gdft", "gecp", "gint", "gvhf", "gvhf_md", "gvhf_rys",
            "mgrid_v2", "mgrid_v3", "pbc", "sem", "solvent"}
core = sorted(lib.glob("*.so"))
if {p.name for p in core} != {f"lib{x}.so" for x in expected}:
    raise ValueError(core)
records = {}
for file in core + [lib / "deps/lib/libxc.so", prefix / "python/cutensor/lib/libcutensor.so.2"]:
    record = {}
    for mode in ("elf", "ptx"):
        result = subprocess.run(["cuobjdump", "--list-" + mode, str(file)],
                                text=True, capture_output=True, check=True)
        listing = result.stdout + result.stderr
        Path(f"{file.name}.{mode}").write_text(listing)
        record[mode] = sorted(set(re.findall(r"sm_(\d+[a-z]?)", listing)))
    print(file.name, record, flush=True)
    if not {"70", "80"}.issubset(record["elf"]):
        raise ValueError(file)
    if file in core and (record["elf"] != ["70", "80"] or record["ptx"]):
        raise ValueError(file)
    dynamic = subprocess.check_output(["readelf", "-d", file], text=True)
    linked = subprocess.check_output(["ldd", file], text=True)
    print(dynamic, linked, flush=True)
    if re.search(r"/home/|/workspace/|/tmp/", dynamic) or "not found" in linked:
        raise ValueError(file)
    for name in re.findall(r"(?:^|\s)(/\S+)", linked):
        path = Path(name).resolve()
        if not any(path.is_relative_to(root) for root in (
                prefix.resolve(), Path("/usr/lib"), Path("/usr/lib64"),
                Path("/opt/devtools/nvidia/cuda-12.6.3"))):
            raise ValueError(path)
    records[file.name] = record
Path("cuda.json").write_text(json.dumps(records, indent=2, sort_keys=True) + "\n")
