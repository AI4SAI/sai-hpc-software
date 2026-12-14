"""Qualification, run by the extracted launcher only, in a single-GPU allocation."""
from collections import Counter
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import sysconfig
import threading

import cupy as cp
from cupy_backends.cuda.libs import cutensor
import gpu4pyscf
from gpu4pyscf.dft.libxc import XCfun, __version__ as xc_version
import numpy
import pyscf
import scipy


def require(test, detail):
    if not test:
        raise RuntimeError(detail)


prefix = Path(os.environ["GPU4PYSCF_ROOT"]).resolve()
python = prefix / "python"
sys.path.insert(0, str(prefix / "share/sai"))
from water import compare

partition = os.environ["SLURM_JOB_PARTITION"]
capability = {"4V100": "70", "8V100V0": "70", "16V100": "70",
              "8A100M40": "80", "8A100M80": "80"}[partition]
require(sys.flags.no_site and sys.version_info[:2] == (3, 11), sys.version)
require(not any("site-packages" in p for p in sys.path), sys.path)
require(cp.cuda.runtime.getDeviceCount() == 1, "single GPU required")
device = cp.cuda.Device(0)
require(device.compute_capability == capability, device.compute_capability)
versions = {name: metadata.version(name) for name in (
    "cupy-cuda12x", "pyscf", "numpy", "scipy", "gpu4pyscf-libxc-cuda12x",
    "cutensor-cu12", "geometric", "networkx", "six", "packaging", "h5py",
    "fastrlock", "setuptools")}
versions.update(gpu4pyscf=gpu4pyscf.__version__, libxc=xc_version)
require((gpu4pyscf.__version__, pyscf.__version__, cp.__version__,
         numpy.__version__, scipy.__version__, versions["gpu4pyscf-libxc-cuda12x"],
         versions["cutensor-cu12"]) ==
        ("1.9.1", "2.14.0", "13.4.1", "1.26.4", "1.13.1", "0.9.0", "2.2.0"), versions)
imports = {m.__name__: str(Path(m.__file__).resolve()) for m in
           (cp, gpu4pyscf, numpy, pyscf, scipy, cutensor)}
require(all(Path(p).is_relative_to(python) for p in imports.values()), imports)
cp.show_config()
# Observe completed calls without replacing the upstream XC implementation.
calls = Counter()


def observe(frame, event, value):
    if event == "return" and frame.f_code is XCfun.compute.__code__ and value:
        if frame.f_locals["self"].on_gpu and all(
                isinstance(a, cp.ndarray) and a.device.id == 0 for a in value.values()):
            calls["gpu_xc"] += 1


threading.setprofile(observe)
sys.setprofile(observe)
try:
    water = compare()
finally:
    sys.setprofile(None)
    threading.setprofile(None)
require(calls["gpu_xc"] > 0, "no GPU XC results")
mapped = sorted({row.split()[-1] for row in Path("/proc/self/maps").read_text().splitlines()
                 if ".so" in row and "/" in row})
for path in mapped:
    if path.startswith("/home/") or "site-packages" in path:
        require(Path(path).is_relative_to(python), path)
for name in ("gpu4pyscf/lib/libgdft.so", "gpu4pyscf/lib/deps/lib/libxc.so",
             "gpu4pyscf/lib/libgvhf.so", "cutensor/lib/libcutensor.so.2",
             "pyscf/lib/deps/lib/libxc.so"):
    require(str(python / name) in mapped, name)
for lib in ("libcudart.so.", "libnvrtc.so."):
    require(any(p.startswith("/opt/devtools/nvidia/cuda-12.6.3/") and
                Path(p).name.startswith(lib) for p in mapped), lib)
require(any(Path(p).name.startswith("libcuda.so.") for p in mapped), "driver")
flags = next(row.split(":")[1].split() for row in Path("/proc/cpuinfo").read_text().splitlines()
             if row.startswith("flags"))
require("avx2" in flags, flags)
rt = cp.cuda.runtime
gpu = rt.getDeviceProperties(0)["name"].decode()
require(("V100" if capability == "70" else "A100") in gpu, gpu)
driver = subprocess.check_output(["nvidia-smi", "--query-gpu=driver_version",
                                  "--format=csv,noheader"], text=True).splitlines()[0]
require(cp.cuda.get_local_runtime_version() == 12060 and cutensor.get_version() == 20200,
        "unexpected CUDA/cuTENSOR runtime")
result = dict(job=os.environ["SLURM_JOB_ID"], partition=partition, host=platform.node(),
              gpu=gpu, cc=capability, pci=device.pci_bus_id, driver=driver, avx2=True,
              avx512f="avx512f" in flags, cupy_linked=rt.runtimeGetVersion(),
              runtime=cp.cuda.get_local_runtime_version(),
              driver_api=rt.driverGetVersion(), water=water, gpu_xc=calls["gpu_xc"],
              exe=sys.executable, abi=sysconfig.get_config_var("SOABI"), py=platform.python_version(),
              versions=versions, imports=imports, sys_path=sys.path, mapped=mapped,
              lock=json.loads(Path(sys.argv[1]).read_text())["sha256"])
print("RESULT", json.dumps(result, sort_keys=True))
Path(sys.argv[2]).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
