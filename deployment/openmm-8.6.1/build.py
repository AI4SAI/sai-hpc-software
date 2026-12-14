#!/usr/bin/env python3
"""Submit isolated native OpenMM builds and acceptance on SAI's V100 partitions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
CONTROL = REPO / 'controller'
PACKAGE = Path(__file__).resolve().parent
sys.path.insert(0, str(CONTROL))
from cp2k_image_driver import APPTAINER, wrap_command
from export_native import export_image
from release_contract import GPU_TARGETS, make_identity
from remote_controller import (SAI_PROJECT_ROOT, TARGETS, container_command, private_scratch,
                               project_batch_directives, project_qos, safe_name)
from source_cache import checksum

PROJECT = SAI_PROJECT_ROOT
BASE = PROJECT / 'containers/base/minimal-v1.sif'
APP = str(APPTAINER)
TARGET_NAMES = tuple(target for target in GPU_TARGETS if TARGETS[target]['cuda_arch'] == '70')


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def execute(argv, **kwargs):
    print('+ ' + shlex.join(map(str, argv)), flush=True)
    return subprocess.run(list(map(str, argv)), check=True, **kwargs)


def recipe_files():
    paths = [path for path in CONTROL.iterdir() if path.suffix in ('.py', '.sh')]
    paths += [PACKAGE / name for name in (
        'build.py', 'metadata.py', 'entry.sh', 'verify.sh', 'lock.json', 'openmm-python',
        'accept.py', 'probe_cuda.py', 'qualify-tests.py', 'qualify-charge.py',
        'diagnose-charge.py', 'pack-permissions.py')]
    return {str(path.relative_to(REPO)): checksum(path) for path in sorted(paths)}


def identity_for(target, files):
    lock = json.loads((PACKAGE / 'lock.json').read_text())
    recipe_digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return make_identity('openmm', 'release', lock['source_ref'], lock['source_sha'],
                         lock['version'], recipe_digest, target)


def schedule(run, request, *, charge=False):
    identity = request['identity']
    partition = identity['partition']
    name = 'charge' if charge else 'job'
    command = ['srun', '--ntasks=1', '--cpu-bind=cores', '/usr/bin/python3',
               str(Path(__file__).resolve()), 'run', str(run)]
    if charge:
        command.append('--charge')
    lines = ['#!/usr/bin/env bash', '#SBATCH --job-name=openmm861-' + partition,
             '#SBATCH --partition=' + partition, '#SBATCH --qos=' + project_qos(PROJECT, identity['target']),
             '#SBATCH --nodes=1', '#SBATCH --ntasks=1', '#SBATCH --gpus-per-node=1',
             '#SBATCH --time=180', '#SBATCH --export=NIL',
             '#SBATCH --output=' + str(run / 'results/slurm-%j.log'),
             *project_batch_directives(PROJECT, run),
             'set -euo pipefail', 'export PATH=/usr/bin:/bin SLURM_EXPORT_ENV=ALL',
             shlex.join(command)]
    script = run / (name + '.sbatch')
    with script.open('x') as stream:
        stream.write('\n'.join(lines) + '\n')
    job = subprocess.check_output(['sbatch', '--parsable', str(script)], text=True).strip().split(';')[0]
    (run / (name + '.id')).write_text(job + '\n')
    print(json.dumps(dict(job=job, run=str(run), identity=identity)), flush=True)


def submit(args):
    safe_name(args.run_id + '-8V100V0')
    files = recipe_files()
    source = args.input.resolve(strict=True)
    lock = json.loads((PACKAGE / 'lock.json').read_text())
    if not (source / 'repository').is_dir() or checksum(source / lock['cython_file']) != lock['cython_sha256']:
        raise ValueError('expected the pinned source and build dependency from fetch-inputs.py')
    for target in TARGET_NAMES:
        partition = TARGETS[target]['partition']
        if args.partition not in ('all', partition):
            continue
        run = PROJECT / 'runs' / (args.run_id + '-' + partition)
        run.mkdir(mode=0o700)
        for name in ('input', 'runtime', 'apptainer-cache', 'results'):
            (run / name).mkdir()
        private_scratch(run / 'runtime')
        private_scratch(run / 'apptainer-cache')
        request = dict(identity=identity_for(target, files), recipe_files=files, recipe=str(REPO),
                       input=str(source), base=str(BASE), base_sha256=checksum(BASE))
        write(run / 'input/request.json', request)
        schedule(run, request)


def container(run, request, payload, *, image=BASE, overlay=None, runtime=False, extra=()):
    source = Path(request['input'])
    # Inputs, trusted scripts and preinstalled dependencies remain read-only.
    binds = [(PACKAGE, '/recipe'), (source, '/input/fixed'),
             (run / 'input', '/input/job'), *extra]
    jobs = min(16, int(os.environ.get('SLURM_CPUS_ON_NODE', '4')))
    command = container_command(image, payload, overlay=overlay, control=CONTROL,
                                jobs=jobs, gpu=True, extra_binds=binds,
                                runtime=run / 'runtime' if runtime else None)
    # Repository policy permits only this per-run results directory for logs.
    index = command.index(str(image))
    command[index:index] = ['--bind', str(run / 'results') + ':/results:rw']
    return wrap_command(PROJECT, run, CONTROL, command)


def checked_request(run):
    if run.parent != PROJECT / 'runs' or run.resolve() != run or run.stat().st_uid != os.getuid():
        raise ValueError('unexpected build location or owner')
    safe_name(run.name)
    request = json.loads((run / 'input/request.json').read_text())
    files = recipe_files()
    target = request['identity']['target']
    if (target not in TARGET_NAMES or request['recipe_files'] != files or request['recipe'] != str(REPO)
            or request['identity'] != identity_for(target, files)
            or not run.name.endswith('-' + request['identity']['partition'])
            or str(BASE) != request['base'] or checksum(BASE) != request['base_sha256']):
        raise ValueError('build identity, recipe or base image changed after submission')
    return request


def check_charge_checkpoint(run, request):
    proof = run / 'results'
    job = (run / 'job.id').read_text().strip()
    state = subprocess.check_output(['sacct', '-X', '-j', job, '-nP',
                                     '--format=JobID,Partition,State'], text=True).strip()
    deps = json.loads((proof / 'dependencies.json').read_text())
    original = json.loads((proof / 'ctest-qualification.json').read_text())
    if (request['identity']['partition'] != '8V100V0' or state != job + '|8V100V0|FAILED'
            or deps['job'] != job or not (run / 'work.ext3').is_file()
            or (proof / 'completed.json').exists() or (proof / 'charge-diagnostic').exists()
            or (proof / 'ctest.exit').read_text().strip() != '8'
            or original['accepted'] is not False or len(original['attempts']) != 1
            or [case['name'] for case in original['attempts'][0]['failures']] != ['TestCpuConstantPotentialForce']):
        raise ValueError('not a stopped 8V100V0 charge-fixture checkpoint')
    return deps


def native_architecture(flags):
    return next(line.split()[-1] for line in flags.splitlines() if line.strip().startswith('-march='))


def run_build(run, *, charge=False):
    request = checked_request(run)
    partition = request['identity']['partition']
    if os.environ['SLURM_JOB_PARTITION'] != partition or not os.environ.get('CUDA_VISIBLE_DEVICES'):
        raise ValueError('a GPU allocation on the requested partition is required')
    os.environ['APPTAINERENV_CUDA_VISIBLE_DEVICES'] = os.environ['CUDA_VISIBLE_DEVICES']
    for key, value in {'TMPDIR': str(run / 'runtime'), 'APPTAINER_TMPDIR': str(run / 'runtime'),
                       'APPTAINER_CACHEDIR': str(run / 'apptainer-cache'),
                       'APPTAINERENV_SAI_BUILD_NODE': os.uname().nodename,
                       'APPTAINERENV_SAI_BUILD_JOB': os.environ['SLURM_JOB_ID'],
                       'APPTAINERENV_SAI_BUILD_PARTITION': partition}.items():
        os.environ[key] = value
    for key in ('APPTAINER_BIND', 'APPTAINER_BINDPATH', 'SINGULARITY_BIND', 'SINGULARITY_BINDPATH',
                'PYTHONPATH', 'PYTHONHOME', 'LD_PRELOAD'):
        os.environ.pop(key, None)
    overlay = run / 'work.ext3'
    if charge:
        deps = check_charge_checkpoint(run, request)
        native = subprocess.check_output(['/usr/bin/gcc', '-march=native', '-Q', '--help=target'], text=True)
        if native_architecture(native) != native_architecture(deps['gcc_native']):
            raise ValueError('qualification CPU differs from the original native target')
    else:
        execute([APP, 'overlay', 'create', '--fakeroot', '--sparse', '--size', '8192', overlay])
    phase = 'charge' if charge else 'build'
    execute(container(run, request, ['/usr/bin/bash', '/recipe/entry.sh', phase], overlay=overlay))
    execute(container(run, request, ['/usr/bin/bash', '/recipe/entry.sh', 'pack'], overlay=overlay))
    squashfs = run / 'final.squashfs'
    with squashfs.open('xb') as output:
        execute(container(run, request, ['/usr/bin/cat', '/workspace/final.squashfs'],
                          overlay=str(overlay) + ':ro'), stdout=output)
    image = run / ('openmm-8.6.1-' + partition + '.sif')
    execute([APP, 'sif', 'new', image])
    execute([APP, 'sif', 'add', '--datatype', '4', '--partfs', '1', '--parttype', '2',
             '--partarch', '2', '--groupid', '1', image, squashfs])
    image.chmod(0o444)
    image_sha = checksum(image)
    (run / 'artifact.path').write_text(str(image) + '\n')
    (run / 'artifact.sha256').write_text(image_sha + '\n')
    prefix = request['identity']['install_prefix']
    accept(run, request, image, prefix, 'sif')
    destination = run / 'extracted'
    export_image(image, image_sha, destination, prefixes=[prefix])
    # Test exported bytes at the compiled absolute prefix using the small base
    # SIF, with no build overlay or final application SIF mounted.
    accept(run, request, BASE, prefix, 'extracted-layout', extra=[(destination, prefix)])
    # Also execute the exported files directly on the compute host.
    environment = dict(os.environ, PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1',
                       OPENMM_CPU_THREADS='2', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1',
                       LD_LIBRARY_PATH=json.loads((PACKAGE / 'lock.json').read_text())['cuda'] + '/lib64')
    with (run / 'results/extracted-native-installation.log').open('w') as output:
        execute([destination / 'bin/openmm-python', '-m', 'openmm.testInstallation'],
                env=environment, stdout=output, stderr=subprocess.STDOUT)
    execute([destination / 'bin/openmm-python', PACKAGE / 'accept.py', '--prefix', destination,
             '--installation-log', run / 'results/extracted-native-installation.log',
             '--output', run / 'results/extracted-native-science.json'], env=environment)
    write(run / 'results/completed.json', dict(accepted=True, identity=request['identity'],
          image=str(image), image_sha256=image_sha, job=os.environ['SLURM_JOB_ID'],
          compile_job=deps['job'] if charge else os.environ['SLURM_JOB_ID'],
          upstream_qualification_sha256=checksum(run / 'results/ctest-qualification.json'),
          node=os.uname().nodename, routes=['sif', 'extracted-layout', 'extracted-native']))
    overlay.unlink()
    squashfs.unlink()


def accept(run, request, image, prefix, label, extra=()):
    command = ['/usr/bin/bash', '/recipe/verify.sh', prefix, label]
    execute(container(run, request, command, image=image, runtime=True, extra=extra))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    submit_parser = sub.add_parser('submit')
    submit_parser.add_argument('--input', type=Path, required=True)
    submit_parser.add_argument('--run-id', required=True)
    submit_parser.add_argument('--partition', choices=['all', '4V100', '16V100', '8V100V0'], default='all')
    sub.add_parser('qualify-charge', help='diagnose the single documented 8V100V0 fixture failure').add_argument(
        '--run-id', required=True)
    run_parser = sub.add_parser('run')
    run_parser.add_argument('run', type=Path)
    run_parser.add_argument('--charge', action='store_true')
    args = parser.parse_args()
    if args.action == 'submit':
        submit(args)
    elif args.action == 'qualify-charge':
        run = PROJECT / 'runs' / (safe_name(args.run_id) + '-8V100V0')
        request = checked_request(run)
        check_charge_checkpoint(run, request)
        schedule(run, request, charge=True)
    else:
        run_build(args.run, charge=args.charge)
