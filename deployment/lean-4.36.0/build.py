#!/usr/bin/env python3
"""Assemble and test a fixed offline Lean/Mathlib installation inside a private SIF."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[2]
PACKAGE = Path(__file__).resolve().parent
CONTROL = REPO / 'controller'
sys.path.insert(0, str(CONTROL))
from cp2k_image_driver import APPTAINER, wrap_command
from remote_controller import container_command, private_scratch
from inventory import inventory

PROJECT = Path('/org/org-open-sai/proj-sai-hpc-software')
BASE = PROJECT / 'containers/base/minimal-v1.sif'
PREFIX = '/opt/apps/lean/4.36.0/DSPRHBM'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write(path, value):
    with Path(path).open('x') as stream:
        json.dump(value, stream, indent=2, sort_keys=True); stream.write('\n')


def call(command, **kwargs):
    print('+ ' + shlex.join(map(str, command)), flush=True)
    return subprocess.run(list(map(str, command)), check=True, **kwargs)


def files():
    paths = [p for p in PACKAGE.iterdir() if p.is_file()]
    paths += [p for p in CONTROL.iterdir() if p.suffix in ('.py', '.sh')]
    return {str(p.relative_to(REPO)): digest(p) for p in sorted(paths)}


def submit(args):
    if not args.run_id.replace('-', '').isalnum():
        raise ValueError('unsafe run id')
    source = args.input.resolve(strict=True)
    call(['sha256sum', '-c', 'SHA256SUMS'], cwd=source)
    request = dict(prefix=PREFIX, partition='DSPRHBM', input=str(source),
                   input_files={p.name: digest(p) for p in source.iterdir() if p.is_file()},
                   base_sha256=digest(BASE), recipe_files=files())
    run = PROJECT / 'runs' / args.run_id
    run.mkdir(mode=0o700)
    for directory in ('results', 'runtime', 'apptainer-cache'):
        (run / directory).mkdir()
    private_scratch(run / 'runtime')
    private_scratch(run / 'apptainer-cache')
    write(run / 'request.json', request)
    script = run / 'job.sbatch'
    script.write_text('\n'.join([
        '#!/usr/bin/env bash', '#SBATCH --job-name=lean436-dsprhbm',
        '#SBATCH --account=proj-sai-hpc-software', '#SBATCH --partition=DSPRHBM',
        '#SBATCH --qos=rush-cpu', '#SBATCH --nodes=1', '#SBATCH --ntasks=1',
        '#SBATCH --cpus-per-task=8', '#SBATCH --mem=32G', '#SBATCH --time=120',
        '#SBATCH --export=NIL', '#SBATCH --chdir=' + str(run),
        '#SBATCH --output=' + str(run / 'results/slurm-%j.log'),
        'set -euo pipefail', 'export PATH=/usr/bin:/bin SLURM_EXPORT_ENV=ALL',
        shlex.join(['srun', '-n1', '-c8', '--cpu-bind=cores', 'python3', '-B',
                    str(PACKAGE / 'build.py'), 'run', str(run)])]) + '\n')
    write(run / 'submission-intent.json', dict(script_sha256=digest(script)))
    result = subprocess.run(['sbatch', '--parsable', str(script)], capture_output=True, text=True)
    (run / 'submission.txt').write_text(result.stdout + result.stderr)
    result.check_returncode()
    job = result.stdout.strip().split(';')[0]
    if not job.isdecimal():
        raise ValueError('ambiguous submission receipt')
    (run / 'job.id').write_text(job + '\n')
    print(json.dumps(dict(job=job, run=str(run))))


def container(run, request, payload, *, image=BASE, overlay=None, runtime=False):
    command = container_command(image, payload, overlay=overlay, control=CONTROL, jobs=8,
        runtime=run / 'runtime' if runtime else None,
        extra_binds=[(PACKAGE, '/recipe'), (Path(request['input']), '/input/fixed')])
    position = command.index(str(image))
    command[position:position] = ['--bind', str(run / 'results') + ':/results:rw']
    return wrap_command(PROJECT, run, CONTROL, command)


def run_build(run):
    run = run.resolve(strict=True)
    if run.parent != PROJECT / 'runs' or os.environ.get('SLURM_JOB_PARTITION') != 'DSPRHBM':
        raise ValueError('unexpected run or partition')
    request = json.loads((run / 'request.json').read_text())
    if request['recipe_files'] != files() or request['base_sha256'] != digest(BASE):
        raise ValueError('frozen recipe changed')
    for name, sha in request['input_files'].items():
        if digest(Path(request['input']) / name) != sha:
            raise ValueError('input changed')
    for key in ('APPTAINER_BIND', 'APPTAINER_BINDPATH', 'SINGULARITY_BIND', 'SINGULARITY_BINDPATH',
                'PYTHONPATH', 'PYTHONHOME', 'LD_PRELOAD'):
        os.environ.pop(key, None)
    os.environ.update(TMPDIR=str(run / 'runtime'), APPTAINER_TMPDIR=str(run / 'runtime'),
                      APPTAINER_CACHEDIR=str(run / 'apptainer-cache'))
    overlay = run / 'work.ext3'
    call([APPTAINER, 'overlay', 'create', '--fakeroot', '--sparse', '--size', '65536', overlay])
    call(container(run, request, ['/usr/bin/bash', '/recipe/entry.sh', 'install'], overlay=overlay))
    call(container(run, request, ['/usr/bin/bash', '/recipe/entry.sh', 'pack'], overlay=overlay))
    squashfs = run / 'final.squashfs'
    with squashfs.open('xb') as stream:
        call(container(run, request, ['/usr/bin/cat', '/workspace/final.squashfs'],
                       overlay=str(overlay) + ':ro'), stdout=stream)
    image = run / 'lean-4.36.0-mathlib-DSPRHBM.sif'
    call([APPTAINER, 'sif', 'new', image])
    call([APPTAINER, 'sif', 'add', '--datatype', '4', '--partfs', '1', '--parttype', '2',
          '--partarch', '2', '--groupid', '1', image, squashfs])
    image.chmod(0o444)
    sha = digest(image)
    call(container(run, request, ['/usr/bin/bash', '/recipe/verify.sh', PREFIX, '/runtime/sif-test'],
                   image=image, runtime=True))
    listing = subprocess.check_output([str(APPTAINER), 'sif', 'list', str(image)], text=True)
    offsets = [int(line.split('|')[3].strip().split('-')[0]) for line in listing.splitlines()
               if 'FS (Squashfs/*System/amd64)' in line]
    if len(offsets) != 1:
        raise ValueError('ambiguous image partition')
    export = run / 'exported'
    call(['unsquashfs', '-no-progress', '-processors', '4', '-no-xattrs', '-offset', str(offsets[0]),
          '-d', export, image, PREFIX.lstrip('/')])
    native = export / PREFIX.lstrip('/')
    if inventory(native) != json.loads((run / 'results/payload.json').read_text()):
        raise ValueError('export differs from installed tree')
    call(['bash', PACKAGE / 'verify.sh', native, run / 'native-test'])
    if files() != request['recipe_files']:
        raise ValueError('recipe changed during job')
    write(run / 'results/completed.json', dict(accepted=True, job=os.environ['SLURM_JOB_ID'],
          image=str(image), image_sha256=sha, prefix=PREFIX, node=os.uname().nodename,
          routes=['overlay', 'readonly-sif-offline', 'exported-native'], request=request))
    package = run / 'administrator'
    call(['python3', '-B', PACKAGE / 'prepare-package.py', run, package])
    call(['python3', '-B', PACKAGE / 'private-rehearsal.py', package, run / 'admin-rehearsal'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('submit')
    p.add_argument('--input', required=True, type=Path)
    p.add_argument('--run-id', required=True)
    sub.add_parser('run').add_argument('run', type=Path)
    args = parser.parse_args()
    submit(args) if args.action == 'submit' else run_build(args.run)
