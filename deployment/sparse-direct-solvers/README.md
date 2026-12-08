# Optional native sparse solver recipe

This directory prepares cuDSS 1.0.0.35 (CUDA 12), PyPardiso 0.4.7 and CPU
MUMPS 5.9.2 for a separate administrator installation. It uses bubblewrap to
build MUMPS and does not produce SIFs. It is not a migration or overlay installer
for the separately validated four-partition SIF delivery; that delivery's
scientific results do not validate this recipe.

| Component | Native prefix | Module changes |
|---|---|---|
| cuDSS | `/opt/devtools/nvidia/cudss/1.0.0.35/cuda12` | Adds a managed block to public `cuda/12.9.1` |
| PyPardiso | `/opt/devtools/intel/oneapi/mkl/2024.2/python/pypardiso-0.4.7` | Adds `PYTHONPATH` and `PYPARDISO_MKL_RT` to public `intel/mkl/2024.2` |
| MUMPS | `/opt/apps/MUMPS/5.9.2` | Creates `MUMPS/5.9.2`, using `openmpi/4.1.6-cuda12.4` and oneMKL LP64 |

The cuDSS prefix overlaps the SIF delivery's native target. The MUMPS prefix
contains that delivery's partition subdirectories. Different existing content
is rejected, including extra files; do not use this installer to layer the two
layouts or bypass its manifest checks. CUDA and MKL modules are changed only by
explicit installation, with their existing content and supported symlinks retained.
This recipe does not establish that its MPI/CUDA stack and cuDSS can be loaded
together in one shell or process.

PyPardiso uses the system oneMKL library. The caller's Python environment must
provide compatible NumPy and SciPy; this recipe does not create an isolated
Python environment or install another MKL distribution. MUMPS builds the
s/d/c/z, common and PORD shared libraries for CPU MPI/OpenMP; GPU offloading is
not enabled.

In an approved build allocation with Python 3.12+, pip, curl, bubblewrap and the
site dependencies, run `python3 -B prepare.py --jobs 8`. `sources.json` pins the
upstream URLs and SHA256 values; `--download-only` and `--offline` are available.
The administrator then runs `./install.sh --check`, `./install.sh --install`
and `./install.sh --verify`. Default operation is the read-only check. Existing
different installations remain untouched.

MUMPS `module help` points to the installed static record
`/opt/apps/MUMPS/5.9.2/share/sai/BUILD-INFO.txt`, readable without running a solver.
It records the source SHA, actual compiler wrappers, loaded modules and exact
Makefile flags. The installer requires this file in the release manifest.
Preparation checks symbols and dynamic linking; file checks and unit tests do
not establish numerical correctness, performance or partition acceptance.
