#!/usr/bin/env bash
# Run only inside the prepare.py build container; produce shared libraries.
set -euo pipefail
umask 022
[[ "$PWD" == /build && -r /source.tar.gz && $# -ge 6 ]] || exit 2
prefix=$1 mkl_prefix=$2 mkl_module=$3 mpi_module=$4 jobs=$5 source_sha=$6
shift 6
dependency_modules=("$@")
export TMPDIR=/build/tmp TMP=/build/tmp TEMP=/build/tmp
for init in /etc/profile.d/lmod.sh /etc/profile.d/modules.sh /usr/share/lmod/lmod/init/bash /usr/share/Modules/init/bash; do
  if [[ -r "$init" ]]; then
    set +u
    source "$init"
    set -u
    break
  fi
done
type module >/dev/null 2>&1 || { echo 'Site module initialization is unavailable.' >&2; exit 2; }
module purge
module load "${dependency_modules[@]}" "$mkl_module" "$mpi_module"
for program in make tar ar ranlib mpicc mpifort nm ldd install; do
  command -v "$program" >/dev/null || { echo "Missing build tool: $program" >&2; exit 2; }
done
fc_version=$(mpifort --version)
cc_version=$(mpicc --version)
[[ "$fc_version" == *'GNU Fortran'* ]] || { echo 'GNU Fortran MPI wrapper required.' >&2; exit 2; }
[[ "$cc_version" == *gcc* || "$cc_version" == *GCC* || "$cc_version" == *'Free Software Foundation'* ]] || exit 2
for library in mkl_scalapack_lp64 mkl_blacs_openmpi_lp64 mkl_gf_lp64 mkl_gnu_thread mkl_core; do
  [[ -r "$mkl_prefix/lib/lib${library}.so" ]] || { echo "Missing MKL library: $library" >&2; exit 2; }
done
printf '%s  /source.tar.gz\n' "$source_sha" | sha256sum --check
tar -xzf /source.tar.gz --no-same-owner --no-same-permissions
source_dir=/build/MUMPS_5.9.2
[[ -f "$source_dir/Makefile" ]] || exit 2
{
  printf 'MKL_LIBDIR = %s/lib\nINSTALL_LIBDIR = %s/lib\n' "$mkl_prefix" "$prefix"
  cat <<'MAKE'
LIBEXT = .a
LIBEXT_SHARED = .so
SONAME = -soname
SHARED_OPT = -shared
FPIC_OPT = -fPIC
RPATH_OPT = -Wl,-rpath,$(INSTALL_LIBDIR) -Wl,-rpath,$(MKL_LIBDIR)
OUTC = -o
OUTF = -o
RM = /bin/rm -f
CC = mpicc
FC = mpifort
EMPTY =
SPACE = $(EMPTY) $(EMPTY)
AR = ar vr$(SPACE)
RANLIB = ranlib
LPORDDIR = $(topdir)/PORD/lib
IPORD = -I$(topdir)/PORD/include
LPORD = -L$(LPORDDIR) -lpord
ORDERINGSF = -Dpord
ORDERINGSC = $(ORDERINGSF)
LORDERINGS = $(LPORD)
IORDERINGSC = $(IPORD)
SCALAP = -L$(MKL_LIBDIR) -lmkl_scalapack_lp64 -lmkl_blacs_openmpi_lp64
LIBBLAS = -L$(MKL_LIBDIR) -lmkl_gf_lp64 -lmkl_gnu_thread -lmkl_core
LIBPAR = $(SCALAP) $(LAPACK)
MUMPS_ARITH_LIBS_d = -L$(libdir) -lsmumps$(PLAT)
MUMPS_ARITH_LIBS_z = -L$(libdir) -lcmumps$(PLAT)
LIBS = $(MUMPS_ARITH_LIBS_$(ARITH)) -Wl,--no-as-needed $(LIBPAR) $(LIBBLAS) -Wl,--as-needed
LIBOTHERS = -lgomp -lpthread -lm -ldl
LIBSEQNEEDED =
CDEFS = -DAdd_
OPTF = -O3 -fPIC -fopenmp -fallow-argument-mismatch
OPTC = -O3 -fPIC -fopenmp -I.
OPTL = -O3 -fopenmp
MAKE
} > "$source_dir/Makefile.inc"
export LD_LIBRARY_PATH="$source_dir/lib:$source_dir/PORD/lib:$mkl_prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
make -C "$source_dir" -j "$jobs" prerequisitesshared
make -C "$source_dir/src" -j "$jobs" libcommonshared
for arithmetic in s d c z; do
  make -C "$source_dir/src" -j "$jobs" "${arithmetic}shared"
done
payload=/build/payload
mkdir -p "$payload/lib" "$payload/include" "$payload/share/sai" "$payload/share/licenses/MUMPS"
for library in smumps dmumps cmumps zmumps mumps_common pord; do
  install -m 755 "$source_dir/lib/lib${library}.so" "$payload/lib/"
done
for arithmetic in s d c z; do
  nm -D --defined-only "$payload/lib/lib${arithmetic}mumps.so" |
    awk -v symbol="${arithmetic}mumps_c" '$NF==symbol {found=1} END {exit !found}'
done
install -m 644 "$source_dir"/include/*.h "$payload/include/"
install -m 644 "$source_dir/Makefile.inc" "$payload/share/sai/Makefile.inc"
for license in "$source_dir"/doc/CeCILL* "$source_dir/PORD/README"; do
  [[ ! -f "$license" ]] || install -m 644 "$license" "$payload/share/licenses/MUMPS/$(basename "$license").upstream"
done
for library in "$payload"/lib/*.so; do
  LD_LIBRARY_PATH="$payload/lib:$LD_LIBRARY_PATH" ldd -r "$library" > /build/link-check.log 2>&1
  if grep -Eq 'not found|undefined symbol' /build/link-check.log; then
    cat /build/link-check.log >&2
    exit 2
  fi
done
{
  printf 'MUMPS 5.9.2\nFeatures: CPU MPI/OpenMP sparse direct solver; s/d/c/z shared libraries, PORD, MKL LP64.\n'
  printf 'Source: https://mumps-solver.org/MUMPS_5.9.2.tar.gz\nSource SHA256: %s\n' "$source_sha"
  printf 'Install prefix: %s\noneMKL prefix: %s\n' "$prefix" "$mkl_prefix"
  printf '\nRequested dependency modules:\n'
  printf '  %s\n' "${dependency_modules[@]}" "$mkl_module" "$mpi_module"
  printf '\nLoaded modules:\n'
  module -t list 2>&1
  printf '\nC MPI wrapper: %s\n%s\n' "$(command -v mpicc)" "$cc_version"
  mpicc --showme
  printf '\nFortran MPI wrapper: %s\n%s\n' "$(command -v mpifort)" "$fc_version"
  mpifort --showme
  printf '\nExact build flags and link dependencies (Makefile.inc):\n'
  cat "$source_dir/Makefile.inc"
  printf '\nBuild checks: exported solver symbols and ldd -r dependency resolution.\n'
  printf 'No numerical, performance or partition acceptance is supplied by this recipe.\n'
  printf 'CPU-only build; GPU offloading is not enabled. This is not the four-partition SIF delivery.\n'
} > "$payload/share/sai/BUILD-INFO.txt"
chmod 644 "$payload/share/sai/BUILD-INFO.txt"
