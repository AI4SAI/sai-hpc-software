#!/usr/bin/env python3
"""Check an explicitly loaded site NCCL, optionally in two local torchrun ranks."""
import argparse
from datetime import timedelta
from importlib import metadata
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from install import has_nccl_soname, verify_library


def check_loaded(library, expected):
    """Compare the mapped file identity, even for same-version NCCL builds."""
    verify_library(library, expected)
    info = library.stat()
    identity = (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
    executable = {}
    for line in Path("/proc/self/maps").read_text().splitlines():
        fields = line.split(None, 5)
        if len(fields) < 6 or "x" not in fields[1] or not fields[5].startswith("/"):
            continue
        major, minor = fields[3].split(":")
        key = (int(major, 16), int(minor, 16), int(fields[4]))
        executable[key] = Path(fields[5])
    if identity not in executable:
        raise ValueError("expected the reviewed site NCCL as the only mapped NCCL")
    # The loader records the resolved path. File names need not match the SONAME.
    for key, path in executable.items():
        if key == identity:
            continue
        other = path.stat()
        if (os.major(other.st_dev), os.minor(other.st_dev), other.st_ino) != key:
            raise ValueError("mapped library changed during inspection")
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        if has_nccl_soname(path):
            raise ValueError("expected the reviewed site NCCL as the only mapped NCCL")


def require_ib(log):
    if not re.search(r"\bvia NET/IB(?:/|\s|$)", log):
        raise ValueError("no NCCL channel reported IB data transport")


def communicate(rank, library, expected):
    import torch
    import torch.distributed as dist

    if metadata.version("deepmd-kit").split("+")[0] != "3.2.0":
        raise ValueError("expected native DeePMD-kit 3.2.0")
    torch.cuda.set_device(rank)
    dist.init_process_group("nccl", timeout=timedelta(seconds=90))
    try:
        device = torch.device("cuda", rank)
        length = torch.tensor([3 if rank == 0 else 0], device=device)
        dist.broadcast(length, src=0)
        total = torch.tensor([rank + 1], device=device)
        dist.all_reduce(total)
        objects = ["NCCL" if rank == 0 else None]
        dist.broadcast_object_list(objects, src=0, device=device)
        if length.item() != 3 or total.item() != 3 or objects != ["NCCL"]:
            raise ValueError("NCCL collective returned unexpected data")
        check_loaded(library, expected)
    finally:
        dist.destroy_process_group()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--transport", choices=("auto", "ib"),
                        help="Run under two local torchrun ranks on an allocated test host.")
    args = parser.parse_args()
    if not args.transport:
        check_loaded(args.library, args.sha256)
        print("site NCCL mapping verified")
        return

    rank = int(os.environ.get("LOCAL_RANK", "-1"))
    if (rank not in (0, 1) or os.environ.get("RANK") != str(rank) or
            os.environ.get("WORLD_SIZE") != "2" or os.environ.get("LOCAL_WORLD_SIZE") != "2"):
        parser.error("expected two local ranks started by torchrun")
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "nccl.log"
        if args.transport == "ib":
            os.environ.update(NCCL_NET="IB", NCCL_IB_DISABLE="0", NCCL_P2P_DISABLE="1",
                              NCCL_SHM_DISABLE="1", NCCL_DEBUG="INFO", NCCL_DEBUG_SUBSYS="ALL",
                              NCCL_DEBUG_FILE=str(log))
        communicate(rank, args.library, args.sha256)
        if args.transport == "ib":
            require_ib(log.read_text())
        print(f"rank {rank} verified site NCCL and collectives ({args.transport})")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
