help([[Libxc 7.2.1, native per-partition build; C/C++, GNU Fortran 13.3;
separate NVHPC 26.3 interface. MAXORDER=4; functional capabilities still apply.
CUDA: SM70+SM80. Select XC_FLAGS_ON_HOST or XC_FLAGS_ON_DEVICE explicitly.
GPU partitions install CUDA Libxc with both host and device execution.
8A100M80 links to the M40 directory; no independent M80 Libxc tests.
]])
conflict("libxc")
local partition = os.getenv("SLURM_JOB_PARTITION")
local models = {
  ["4V100"] = "AMD Ryzen 9 9950X3D 16-Core Processor",
  ["16V100"] = "AMD Ryzen Threadripper PRO 5995WX 64-Cores",
  ["8A100M40"] = "AMD Ryzen Threadripper PRO 5975WX 32-Cores",
  ["8A100M80"] = "AMD Ryzen Threadripper PRO 5975WX 32-Cores",
  ["8V100V0"] = "Intel(R) Xeon(R) Gold 6146 CPU @ 3.20GHz",
}
if mode() == "load" then
  if not partition or not models[partition] then LmodError("Use a supported Slurm partition.") end
  local f = io.open("/proc/cpuinfo", "r")
  local info = f and f:read("*a") or ""
  if f then f:close() end
  local model = info:match("model name%s*:%s*([^\n]+)")
  if model then model = model:gsub("%s+$", "") end
  if model ~= models[partition] then LmodError("CPU differs from the qualified native build.") end
end
local root = pathJoin("/opt/devtools/libxc/7.2.1", partition or "DSPRHBM", "cuda-gnu13")
pushenv("LIBXC_ROOT", root)
pushenv("Libxc_DIR", pathJoin(root, "lib/cmake/Libxc"))
pushenv("LIBXC_NVFORTRAN_ROOT", pathJoin(root, "fortran/nvhpc26.3"))
prepend_path("PATH", pathJoin(root, "bin"))
prepend_path("LD_LIBRARY_PATH", pathJoin(root, "lib"))
prepend_path("LIBRARY_PATH", pathJoin(root, "lib"))
prepend_path("CPATH", pathJoin(root, "include"))
prepend_path("PKG_CONFIG_PATH", pathJoin(root, "lib/pkgconfig"))
prepend_path("LD_LIBRARY_PATH", "/opt/devtools/gcc/13.3.0/lib64")
prepend_path("LD_LIBRARY_PATH", "/opt/devtools/nvidia/cuda-12.4.1/lib64")
prepend_path("CMAKE_PREFIX_PATH", root)
