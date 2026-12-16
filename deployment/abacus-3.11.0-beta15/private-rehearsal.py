#!/usr/bin/env python3
"""Exercise the administrator installer and native programs in a private root."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
import install as deployment

PACKAGE = deployment.PACKAGE
ROOT = PACKAGE.parent / (PACKAGE.name + '-rehearsal')
PHYSICAL = ROOT / 'physical'


def write(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write('\n')


def install():
    deployment.require(ROOT.is_relative_to(deployment.ORIGIN / 'tasks'), 'not a private task root')
    ROOT.mkdir(exist_ok=True)
    PHYSICAL.mkdir(exist_ok=True)
    release = deployment.load_release()
    deployment.install(release, PACKAGE, PHYSICAL)
    module = (PACKAGE / deployment.MODULE.name).read_text()
    modules = ROOT / 'modules/abacus'
    modules.mkdir(parents=True, exist_ok=True)
    # The only module change for rehearsal is its application path.
    target = modules / deployment.MODULE.name
    text = module.replace('/opt/apps/abacus/', str(PHYSICAL / 'opt/apps/abacus') + '/')
    if target.exists():
        deployment.require(target.read_text() == text, 'private module changed')
    else:
        target.write_text(text)
    write(ROOT / 'install.json', dict(release_sha256=deployment.digest(PACKAGE / 'release.json'),
          module_sha256=deployment.digest(target), physical_root=str(PHYSICAL), verified=True))


def submit(partitions=None):
    release = deployment.load_release()
    deployment.require((ROOT / 'install.json').exists(), 'private install required')
    reference = json.loads((PACKAGE / 'native-reference.json').read_text())
    deployment.require(reference['release_sha256'] == deployment.digest(PACKAGE / 'release.json'),
                       'wrong native reference')
    allowed = {d['partition'] for d in release['deliveries']}
    selected = set(partitions) if partitions else allowed
    deployment.require(bool(selected) and selected <= allowed, 'invalid rehearsal selection')
    for delivery in release['deliveries']:
        partition = delivery['partition']
        if partition not in selected:
            continue
        output = ROOT / partition
        if output.exists():
            print(partition, 'existing task; not resubmitting', flush=True)
            continue
        output.mkdir()
        ref = reference['partitions'][partition]
        for name, case in ref['cases'].items():
            folder = output / 'cases' / name
            folder.mkdir(parents=True)
            for relative, spec in case['inputs'].items():
                source = deployment.ORIGIN / spec['source']
                deployment.require(deployment.digest(source) == spec['sha256'], 'reference input changed')
                target = folder / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        write(output / 'request.json', dict(partition=partition, reference=ref,
              release_sha256=deployment.digest(PACKAGE / 'release.json'),
              script_sha256=deployment.digest(Path(__file__))))
        script = output / 'job.sh'
        script.write_text('''#!/usr/bin/env bash
set -eo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export LD_LIBRARY_PATH="" LD_PRELOAD="" PYTHONPATH=""
unset PYTHONHOME
source /etc/profile.d/lmod.sh
module purge
module use /opt/modules/modulefiles/devtools /opt/modules/modulefiles/apps
module use ''' + shlex.quote(str(ROOT / 'modules')) + '''
module load abacus/3.11.0-beta15-auto
set -u
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export SLURM_EXPORT_ENV=ALL
export OMPI_MCA_plm_slurm_args=--external-launcher PRTE_MCA_plm_slurm_args=--external-launcher
export NCCL_DEBUG=INFO NCCL_DEBUG_SUBSYS=INIT,COLL
export CUSOLVERMP_LOG_LEVEL=5 CUSOLVERMP_LOG_MASK=31
export TMPDIR=''' + shlex.quote(str(output / 'tmp')) + '''
mkdir -p "$TMPDIR"
module -t list > ''' + shlex.quote(str(output / 'modules.txt')) + ''' 2>&1
python3 -B ''' + shlex.quote(str(Path(__file__))) + ' run ' + shlex.quote(partition) + '''
module unload abacus/3.11.0-beta15-auto
[[ -z "${SAI_ABACUS_PREFIX:-}" && -z "${SAI_ABACUS_NATIVE_PARTITION:-}" && -z "${ABACUS_ROOT:-}" ]]
printf 'PASS\\n' > ''' + shlex.quote(str(output / 'module-unloaded.txt')) + '\n')
        command = ['sbatch', '--parsable', '--account=proj-sai-hpc-software', '--partition=' + partition,
                   '--nodes=2', '--ntasks-per-node=1', '--time=00:30:00',
                   '--chdir=' + str(output), '--output=' + str(output / 'slurm-%j.log'),
                   '--job-name=b15-native-' + partition]
        if partition != 'DSPRHBM':
            command += ['--gpus-per-node=1', '--qos=rush-1o2gpu']
        else:
            command += ['--cpus-per-task=2', '--mem=12G', '--qos=rush-cpu']
        if partition == '8V100V0':
            command += ['--exclude=8v100v0n02']
        command += [str(script)]
        write(output / 'submission-intent.json', dict(command=command))
        result = subprocess.run(command, capture_output=True, text=True)
        (output / 'submission.txt').write_text(result.stdout + result.stderr)
        result.check_returncode()
        job = result.stdout.strip().split(';')[0]
        deployment.require(job.isdecimal(), 'ambiguous sbatch receipt')
        (output / 'job.id').write_text(job + '\n')
        print(partition, job, flush=True)


def run(partition):
    output = ROOT / partition
    request = json.loads((output / 'request.json').read_text())
    deployment.require(request['script_sha256'] == deployment.digest(Path(__file__)), 'script changed')
    deployment.require(request['release_sha256'] == deployment.digest(PACKAGE / 'release.json'), 'release changed')
    deployment.require(os.environ['SLURM_JOB_PARTITION'] == partition and
                       not Path('/.singularity.d').exists(), 'wrong native allocation')
    delivery = next(d for d in deployment.load_release()['deliveries'] if d['partition'] == partition)
    spec, = delivery['installations']
    prefix = PHYSICAL / spec['prefix'].lstrip('/')
    binary = prefix / 'bin/abacus'
    deployment.require(shutil.which('abacus') == str(binary) and
                       os.environ['ABACUS_ROOT'] == str(prefix), 'wrong module executable')
    plan = deployment.runtime_plan(deployment.load_release())[spec['prefix']]
    deployment.verify_records(prefix, {row['path']: row for row in plan['files']})
    loader = subprocess.check_output(['ldd', str(binary)], text=True)
    (output / 'ldd.txt').write_text(loader)
    deployment.require('not found' not in loader, 'missing native dependency')
    flavour = 'cpu' if partition == 'DSPRHBM' else 'cuda'
    libxc = '/opt/devtools/libxc/7.2.1/' + partition + '/' + flavour + '-gnu13/lib/'
    deployment.require(os.environ.get('LIBXC_ROOT') == libxc.removesuffix('/lib/'),
                       'module Libxc root differs from the pinned beta15 selection')
    expected_module = 'libxc/7.2.1-' + flavour + '-auto'
    deployment.require(expected_module in os.environ.get('LOADEDMODULES', '').split(':'),
                       'selected Libxc module is not loaded')
    deployment.require(re.search(r'libxc\.so\S*\s+=>\s+' + re.escape(libxc), loader), 'wrong public Libxc')
    for lib, relative in [('libtorch_cpu.so', 'dependencies/libtorch/lib/'), ('libnep_cpu.so', 'dependencies/nep/lib/')]:
        deployment.require(re.search(re.escape(lib) + r'\S*\s+=>\s+' + re.escape(str(prefix) + '/' + relative), loader),
                           'private native library was not loaded: ' + lib)
    info = subprocess.check_output([str(binary), '--info'], text=True, stderr=subprocess.STDOUT)
    (output / 'info.txt').write_text(info)
    values = {}
    for name, case in request['reference']['cases'].items():
        folder = output / 'cases' / name
        for relative, file in case['inputs'].items():
            deployment.require(deployment.digest(folder / relative) == file['sha256'], 'input changed')
        command = ['mpirun', '-np', '2', '--map-by', 'ppr:1:node', '--bind-to', 'none', str(binary)]
        with (folder / 'native.log').open('x') as log:
            subprocess.run(command, cwd=folder, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
        logs = list(folder.glob('OUT.*/running_scf.log'))
        deployment.require(len(logs) == 1, 'missing SCF log')
        text = logs[0].read_text()
        energies = re.findall(r'FINAL_ETOT_IS\s+([-+0-9.eE]+)', text)
        deployment.require(bool(energies) and '#SCF IS CONVERGED#' in text, 'native SCF did not converge')
        energy = float(energies[-1])
        error = abs(energy - case['energy_ev'])
        deployment.require(math.isfinite(energy) and error <= request['reference']['tolerance_ev'],
                           'native energy differs: ' + name)
        values[name] = dict(energy_ev=energy, error_ev=error, running_sha256=deployment.digest(logs[0]),
                            stdout_sha256=deployment.digest(folder / 'native.log'))
    write(output / 'result.json', dict(verified=True, partition=partition, cases=values,
          job=os.environ['SLURM_JOB_ID'], image_sha256=delivery['image_sha256'],
          binary_sha256=deployment.digest(binary), libxc_root=libxc,
          libxc_module=expected_module,
          nodes=os.environ['SLURM_JOB_NODELIST'], ldd_sha256=deployment.digest(output / 'ldd.txt')))
    print('PRIVATE_NATIVE_ACCEPTANCE_PASSED', partition, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install', 'submit', 'run'])
    parser.add_argument('partition', nargs='?')
    parser.add_argument('--partitions', nargs='+', choices=deployment.PARTITIONS)
    args = parser.parse_args()
    if args.action == 'run':
        run(args.partition)
    elif args.action == 'submit':
        submit(args.partitions)
    else:
        install()
