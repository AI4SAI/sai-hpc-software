# Commercial VASP Known-Issues Audit, VTST, and Cell-Constraint Maintenance Guide

VASP is proprietary commercial software licensed by VASP Software GmbH and is installed
separately by licensed site administrators under `/opt/apps/vasp` with Tcl modulefiles
under `/opt/modules/modulefiles/apps/vasp`.

**License boundary**: Never commit VASP source files, VASP Makefiles, or proprietary
upstream patch diffs to this public repository. This directory contains **only**
public-fact metadata (`known_issues_catalog.json`), a strictly read-only capability
auditor (`audit.py`), and a copyright-safe build/verification checklist.

## 1. Read-Only Live Installation Audit

An authorized maintainer who belongs to the site VASP Unix group can run the read-only
auditor against `/opt/apps/vasp` and `/opt/modules/modulefiles/apps/vasp` without
modifying any files or executing VASP binaries:

```bash
# Markdown inventory + capability + known-issues summary
bash deployment/vasp-maintenance/audit.sh

# Machine-readable JSON report
bash deployment/vasp-maintenance/audit.sh --format json

# Offline known-issues lookup for any single VASP version (no /opt access needed)
bash deployment/vasp-maintenance/audit.sh --check-version 6.6.0 --format json
```

The auditor checks:

- Modulefile target directories (including `avx2` / `avx512` SIMD auto-detect paths) and
  missing target directories.
- Executable ELF SHA-256 digests and static capability markers (requires ELF magic and
  execute permission bits; clearly distinguished from runtime functional validation, and
  exporting only a closed set of shareable structured fields without free-form local notes):
  - **VTST**: parsed numeric `VTST: version <X.Y>` banner and public VTST hooks
    (`chain_stress_`, `neb_init_`, `dimer_init_`).
  - **Cell constraints**: community `OPTCELL`-based `constr_cell_relax.F` (`OPTCELL`) and
    native VASP `LATTICE_CONSTRAINTS` / `ICONST`.
  - **Features**: OpenACC/GPU libraries, HDF5, Wannier90, solvation, and validated
    `SCF_KPAR_FIX.json` patch receipts (requires `known_issue: 66` plus explicit success
    confirmation such as `status: "applied"` or `applied: true`; failed, incomplete, or
    malformed receipts are reported as `unverified`, never as confirmed fixes).
- Per-version applicable issues from `known_issues_catalog.json` (sourced from the public
  [VASP Wiki Known issues](https://vasp.at/wiki/index.php/Known_issues) table up through
  `KnownIssue126`).

## 2. Known-Issues Triage and Backport Policy

1. **Prefer official point releases over manual cross-version backports**:
   - **VASP 6.6.0 -> 6.6.1** resolves **Known Issue #94** (critical: incorrect forces for
     collinear spin-polarized `ISPIN=2` meta-GGA calculations), **#93** (OpenACC GPU
     `LCALCEPS` Born effective charges), **#72** (2D Coulomb truncation noisy potential),
     **#69** (`ISPIN=2` + `KPOINTS_OPT` partial DOS), **#95** (GRACE/VASPml interface),
     and `LATTICE_CONSTRAINTS` fixes for `IBRION=1,2`. If a site license covers only
     `6.6.0`, apply the official `pot.F.patch` shipped in the VASP portal for `6.6.0`.
   - **Known Issue #66 (`KPAR > 1` SCF deadlock)**: Official upstream patches
     (`kpar_scf_fix_rel66_rel65.zip`, MR!1520 + MR!1574) are directly applicable to
     `6.4.x` / `6.5.x` / `6.6.x` (note that `6.6.0` contains MR!1520 in standard `ELMIN`
     only; MR!1574 still applies for `ELMIN_ALL`, linear response, and `subrot_scf`).
   - **Known Issue #126 (noncollinear `vasp_ncl` electron-phonon long-range potential)**:
     Official wiki documents a targeted one-line workaround in `src/elphon_potential.F`.
   - **Do NOT hand-backport multi-release refactors**: Issues fixed in `6.4.3`, `6.5.0`,
     `6.5.1`, or `6.6.0` without an official standalone patch involve cross-module internal
     changes; advise users to upgrade to the fixed release or apply the official INCAR
     workaround instead of maintaining unaudited forks.
   - **Open upstream issues with INCAR workarounds**: Document workarounds clearly (for
     example `#99` NVIDIA OpenACC hybrid DAV race -> `ALGO=Damped`; `#114` noncollinear
     linear response on GPU -> CPU with `OMP_NUM_THREADS=1`; `#71` MPI+OpenMP `LDA+U` ->
     `OMP_NUM_THREADS=1`; `#111` `ALGO=All` from `ISTART=0` -> pre-converge with
     `ALGO=Normal`; `#124` `KERNEL_TRUNCATION/LCOARSEN=.FALSE.`).

## 3. On-Site Build Checklist for VTST and `constr`

All builds must be executed on authorized licensed hosts by a licensed VASP maintainer.

### VTST (Apache-2.0 `henkelmangroup/vtstcode`)

1. Fetch the matching Apache-2.0 directory from
   `https://github.com/henkelmangroup/vtstcode` (`vtstcode6.4.3`, `vtstcode6.5.1`,
   `vtstcode6.6.0`, or `vtstcode6.6.1`).
2. For `6.4.x` / `6.5.1` / `6.6.0`, also include the one-line `dimer.F` conjugate-gradient
   rotation fix (`FNold = FN`) landed in `vtstcode6.6.1` (commit `68930c55`).
3. Follow the official UT Austin integration hooks (`henkelmangroup/vtsttools`):
   - Copy `vtstcode*/*` into a dedicated build tree copy (keeping the vanilla source tree
     untouched).
   - Update `src/main.F` (`CALL chain_init(T_INFO, IO)` and passing `TSIF` to
     `CALL CHAIN_FORCE(...)`).
   - Add VTST object files and `pyamff_fortran/*.o ml_pyamff.o` before `chain.o` in
     `src/.objects`, add `pyamff_fortran` to `LIB=` in `src/makefile`, and add `libs` to
     `dependencies:` for parallel builds.
4. Install alongside vanilla executables with a clear suffix (for example `vasp_std_vtst`,
   `vasp_gam_vtst`, `vasp_ncl_vtst`), verify `audit.sh` detects `vtst_marker: true` and the
   expected parsed numeric `vtst_version`, and run a bounded NEB/dimer functional test on a
   compute node (static markers alone do not replace runtime validation).

### Cell Constraints (`constr` vs Native `LATTICE_CONSTRAINTS`)

- **Native VASP (`6.4.3+`)**: `LATTICE_CONSTRAINTS = .TRUE./.FALSE. ...` works on
  orthorhombic Cartesian axes without recompiling, subject to Known Issue #34 in `6.4.3`
  (`ISIF=4,5`, fixed in `6.5.1`) and `IBRION=1,2` fixes in `6.6.1`. For general vector
  length/angle constraints in oblique cells, use `ICONST`.
- **`OPTCELL`-reading `constr_cell_relax.F` variant**: Workflows requiring arbitrary 3x3
  `FCELL(i,j)` masking via an `OPTCELL` file need a dedicated build variant (for example
  `vasp_std_constr`, `vasp_gam_constr`, `vasp_ncl_constr`). Keep it separate from the
  vanilla executables, verify `audit.sh` detects `optcell_marker: true`, and validate
  relaxation behavior on a compute node.

### Dual-ISA Build Hygiene (`avx2` vs `avx512`)

- Build `avx2` targets on an AVX2 host (or pass explicit `-tp x86-64-v3` consistently to
  Fortran, C, C++, and linker flags, including C timing libraries). Never reuse `-tp host`
  objects compiled on an AVX-512 host inside an `avx2` install directory, as AVX-512
  instructions in helper libraries cause `SIGILL` on AVX2 compute nodes.
- After publishing new executables, run `audit.sh --format json` and record SHA-256
  receipts alongside bounded smoke tests (`vasp_std` vanilla, VTST NEB/dimer, and
  `OPTCELL` / `LATTICE_CONSTRAINTS` relaxation).
