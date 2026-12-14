help([[GPU4PySCF 1.9.1 (CUDA 12.6, sm70 and sm80).
Use gpu4pyscf-python script.py in a GPU allocation. Ordinary python is unchanged.]])
whatis("GPU4PySCF 1.9.1 / PySCF 2.14.0 / CPython 3.11 / V100 and A100")
local root = "/opt/apps/gpu4pyscf/1.9.1"
prepend_path("PATH", pathJoin(root, "bin"))
pushenv("GPU4PYSCF_ROOT", root)
