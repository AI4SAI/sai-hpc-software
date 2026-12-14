#!/usr/bin/env bash
set -euo pipefail
prefix=${1:?prefix}
label=${2:?label}
export PATH=/usr/bin:/bin
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
unset PYTHONHOME PYTHONPATH
export TMPDIR=/runtime
export OPENMM_CPU_THREADS=2 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export LD_LIBRARY_PATH=/.singularity.d/libs
test ! -e /workspace/build
test ! -e /workspace/source
test ! -e /workspace/build-dependencies
test ! -w "$prefix"
"$prefix/bin/openmm-python" -m openmm.testInstallation > "/results/$label-installation.log" 2>&1
"$prefix/bin/openmm-python" /recipe/accept.py --prefix "$prefix" \
  --installation-log "/results/$label-installation.log" --output "/results/$label-science.json"
