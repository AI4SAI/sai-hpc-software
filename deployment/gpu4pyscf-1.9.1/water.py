"""Compare native PySCF and GPU4PySCF on the same water geometry and grid."""
import json
import cupy as cp
import numpy as np
from pyscf import dft, gto
from gpu4pyscf import dft as gpu_dft


def solve(engine):
    mol = gto.M(atom="O 0 0 0; H 0.96 0 0; H -0.24 0.93 0", basis="sto-3g", verbose=4)
    mf = engine.RKS(mol).density_fit(auxbasis="weigend")
    mf.xc = "lda,vwn"
    mf.grids.atom_grid = (40, 110)
    mf.grids.prune = None
    mf.small_rho_cutoff = 0
    mf.conv_tol = 1e-12
    energy = float(mf.kernel())
    if not mf.converged or not np.isfinite(energy):
        raise RuntimeError("SCF failed")
    gradient = mf.nuc_grad_method()
    grad = cp.asnumpy(gradient.kernel())
    on_gpu = engine is gpu_dft
    for obj in (mf, mf._numint, gradient):
        expected = "gpu4pyscf." if on_gpu else "pyscf."
        if not type(obj).__module__.startswith(expected):
            raise RuntimeError(type(obj))
    if isinstance(mf.mo_coeff, cp.ndarray) != on_gpu:
        raise RuntimeError("unexpected MO backend")
    if on_gpu:
        cp.cuda.runtime.deviceSynchronize()
    if grad.shape != (3, 3) or not np.isfinite(grad).all():
        raise RuntimeError(grad)
    return dict(energy=energy, gradient=grad.tolist(), solver=type(mf).__module__,
                mo=type(mf.mo_coeff).__module__, grad=type(gradient).__module__)


def compare():
    cpu, gpu = solve(dft), solve(gpu_dft)
    de = abs(cpu["energy"] - gpu["energy"])
    dg = float(np.abs(np.subtract(cpu["gradient"], gpu["gradient"])).max())
    result = dict(cpu=cpu, gpu=gpu, de=de, dg=dg)
    print("WATER", json.dumps(result))
    if de > 1e-8 or dg > 2e-6:
        raise RuntimeError("CPU/GPU disagreement")
    return result


if __name__ == "__main__":
    compare()
