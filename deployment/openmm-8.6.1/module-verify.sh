#!/usr/bin/env bash
set -eo pipefail
prefix=$1
modules=$2
proof=$3
package=$4
source /etc/profile.d/lmod.sh
module purge
module use "$modules"
original_path=$PATH
module show openmm/8.6.1-auto > "$proof/module-show.log" 2>&1
module load openmm/8.6.1-auto
set -u
test "${SAI_OPENMM_PREFIX:?}" = "$prefix"
test "$(command -v python)" = "$prefix/bin/python"
test "$(command -v openmm-python)" = "$prefix/bin/openmm-python"
module -t list > "$proof/modules-loaded.log" 2>&1
openmm-python -m openmm.testInstallation > "$proof/testInstallation.log" 2>&1
openmm-python "$package/accept.py" --prefix "$prefix" \
  --installation-log "$proof/testInstallation.log" --output "$proof/science.json"
set +u
module unload openmm/8.6.1-auto
test "$PATH" = "$original_path"
test -z "${SAI_OPENMM_PREFIX:-}"
printf 'Module load, native execution and unload passed.\n' > "$proof/module-lifecycle.txt"
