"""Record a trial and five science jobs, or recheck an existing handoff."""
import argparse
import csv
import json
import math
from pathlib import Path

from install import MANIFEST, MODULE, PARTITIONS, SIF, digest, require

parser = argparse.ArgumentParser()
parser.add_argument("base", type=Path)
parser.add_argument("--record", nargs=6, type=int, metavar="JOB",
                    help="private trial ID followed by five single-GPU science IDs")
args = parser.parse_args()
base = args.base
release = json.loads((base / "release.json").read_text())
evidence = base / "evidence"
with (evidence / "sacct.psv").open() as stream:
    accounting = {r["JobID"]: r for r in csv.DictReader(stream, delimiter="|")}


def successful(job):
    row = accounting[str(job)]
    require(row["Account"] == "proj-sai-hpc-software" and row["State"] == "COMPLETED"
            and row["ExitCode"] == "0:0" and "gres/gpu=1" in row["AllocTRES"].split(","), row)
    return row


if args.record:
    require(not release["accepted"], "will not replace an existing qualification")
    trial, *science = args.record
    require(len(set(args.record + [release["build"], release["pack"]])) == 8,
            "expected distinct build, pack, trial and science jobs")
    release["trial"] = trial
    release["accepted"] = {successful(job)["Partition"]: job for job in science}
for stage in ("build", "pack", "trial"):
    successful(release[stage])
require(set(release["sha256"]) == {MANIFEST.name, MODULE.name, SIF.name}, "package inventory")
for name, checksum in release["sha256"].items():
    require(digest(base / name) == checksum, name)
require(set(release["accepted"]) == PARTITIONS, "incomplete partition set")
for partition, job in release["accepted"].items():
    row = successful(job)
    log = (evidence / f"logs/water-{job}.log").read_text()
    data = json.loads((evidence / f"logs/result-{job}.json").read_text())
    raw, = [json.loads(line[7:]) for line in log.splitlines() if line.startswith("RESULT ")]
    require(raw == data and "MODULE_RESTORE_PASS" in log, job)
    require(data["job"] == str(job) and row["Partition"] == partition == data["partition"]
            and row["NodeList"] == data["host"].split(".")[0], job)
    require(data["lock"] == release["sha256"] and any(
        line.startswith("verify PASS ") and line.endswith(data["lock"][MANIFEST.name])
        for line in log.splitlines()), job)
    require(data["gpu_xc"] > 0 and data["runtime"] == 12060 and data["avx2"]
            and data["cc"] == ("80" if "A100" in partition else "70"), job)
    water = data["water"]
    cpu, gpu = water["cpu"], water["gpu"]
    require(cpu["mo"] == "numpy" and gpu["mo"] == "cupy", job)
    de = abs(cpu["energy"] - gpu["energy"])
    diffs = [abs(x-y) for a, b in zip(cpu["gradient"], gpu["gradient"], strict=True)
             for x, y in zip(a, b, strict=True)]
    require(len(diffs) == 9 and all(map(math.isfinite, diffs)), job)
    require(de == water["de"] <= 1e-8 and max(diffs) == water["dg"] <= 2e-6, job)
    print(partition, job, row["NodeList"], data["gpu"], de, max(diffs), "PASS")

if args.record:
    pending = base / "release.json.tmp"
    with pending.open("x") as stream:
        json.dump(release, stream, indent=2)
        stream.write("\n")
    pending.replace(base / "release.json")
