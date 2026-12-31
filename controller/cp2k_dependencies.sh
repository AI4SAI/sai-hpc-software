#!/usr/bin/env bash
# Run inside the CP2K build container after loading its compiler/BLAS modules.
set -euo pipefail
work=${1:?dependency build directory required}
prefix=${2:?dependency install prefix required}
cp2k_source=${3:?pinned CP2K source directory required}
updates=${4:?verified source updates directory required}
jobs=${BUILD_JOBS:-8}
native_flags=${CP2K_NATIVE_FLAGS:--O3 -march=native -mtune=native}
# Read the declaration without executing the upstream installer. Release and
# development use different Fortran APIs and must not share a hard-coded pin.
resolver="$(dirname "$0")/cp2k_spack.py"
read -r tblite_version checksum _ toolchain < <(python3 "$resolver" pin tblite "$cp2k_source")
mkdir -p "$work" "$prefix"
export CMAKE_PREFIX_PATH="$prefix${CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}"
export PKG_CONFIG_PATH="$prefix/lib/pkgconfig:$prefix/lib64/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
sha256sum "$toolchain" >> "$work/source-archives.sha256"
printf 'CP2K_TBLITE_VERSION %s\n' "$tblite_version"

build_source() {
  local name=$1 source=$2
  local extra=()
  if [[ "$name" == mstore ]]; then
    # The bundled mctc-lib export references OpenMP but fails to discover its
    # imported target. Define it after mstore's project() enables Fortran,
    # without modifying either upstream source or disabling OpenMP.
    printf '%s\n' 'find_package(OpenMP REQUIRED COMPONENTS Fortran)' > "$work/mstore-openmp.cmake"
    sha256sum "$work/mstore-openmp.cmake" >> "$work/source-archives.sha256"
    extra+=(-DCMAKE_PROJECT_mstore_INCLUDE:FILEPATH="$work/mstore-openmp.cmake")
  fi
  cmake -S "$source" -B "$work/$name-build" \
    -DCMAKE_C_COMPILER="${CC:?explicit CP2K C compiler required}" \
    -DCMAKE_CXX_COMPILER="${CXX:?explicit CP2K C++ compiler required}" \
    -DCMAKE_Fortran_COMPILER="${FC:?explicit CP2K Fortran compiler required}" \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$prefix" \
    -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
    -DCMAKE_C_FLAGS="$native_flags" -DCMAKE_CXX_FLAGS="$native_flags" -DCMAKE_Fortran_FLAGS="$native_flags" \
    -DCMAKE_INSTALL_RPATH='$ORIGIN/../lib' -DCMAKE_INSTALL_RPATH_USE_LINK_PATH=FALSE \
    -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF -DWITH_TESTS=OFF \
    -DTBLITE_WITH_TESTS=OFF -D"$name-dependency-method=cmake" \
    -DFETCHCONTENT_FULLY_DISCONNECTED=ON "${extra[@]}"
  cmake --build "$work/$name-build" --parallel "$jobs"
  cmake --install "$work/$name-build"
}

# The complete archive authenticates every bundled source, including DFT-D4.
archive="$updates/tblite-$tblite_version.tar.xz"
printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check --status
printf '%s  %s\n' "$checksum" "$archive" >> "$work/source-archives.sha256"
mkdir -p "$work/tblite-source"
tar --no-same-owner --strip-components=1 -xJf "$archive" -C "$work/tblite-source"
read -r dftd4_version _ _ dftd4_toolchain < <(python3 "$resolver" pin dftd4 "$cp2k_source")
sha256sum "$dftd4_toolchain" >> "$work/source-archives.sha256"
if [[ "$tblite_version" == 0.6.0 ]]; then
  for entry in \
  's-dftd3 simple-dftd3-1.4.0-gradient-fixes.patch 6a20b4622821018954a204a33dcb2128ddfaec04a37f3b4a625a71058ba2a40b' \
  'dftd4 dftd4-4.2.0-gradient-fixes.patch 5335cb7d02a8c3141f28967ef61418f425fb1e638d51fe75618b700321d9087a'; do
    read -r name patch_name checksum <<< "$entry"
    patch_file="$(dirname "$toolchain")/$patch_name"
    printf '%s  %s\n' "$checksum" "$patch_file" | sha256sum --check --status
    printf '%s  %s\n' "$checksum" "$patch_file" >> "$work/source-archives.sha256"
    patch --batch --forward -l -d "$work/tblite-source/subprojects/$name" -p1 < "$patch_file"
  done
fi
# This bundled DFT-D4 version discovers mstore even with tests disabled.
for name in toml-f mctc-lib multicharge s-dftd3 mstore dftd4; do
  build_source "$name" "$work/tblite-source/subprojects/$name"
done
# Check the installed version before linking CP2K against the bundle.
[[ "$(pkg-config --modversion dftd4)" == "$dftd4_version" ]]
build_source tblite "$work/tblite-source"
