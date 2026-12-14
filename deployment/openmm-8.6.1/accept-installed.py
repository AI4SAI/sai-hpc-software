#!/usr/bin/env python3
"""Submit real Slurm module checks after private trial or administrator install."""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

PACKAGE = Path(__file__).resolve().parent
sys.path.insert(0, str(PACKAGE / 'tools' if (PACKAGE / 'tools').is_dir() else PACKAGE.parents[1] / 'controller'))
from remote_controller import (SAI_PROJECT_ROOT, container_command, private_scratch,
                               project_batch_directives, project_qos, safe_name)
from cp2k_image_driver import wrap_command

PROJECT = SAI_PROJECT_ROOT
BASE = PROJECT / 'containers/base/minimal-v1.sif'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/'))
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--run', type=Path)
    args = parser.parse_args()
    safe_name(args.run_id + '-8V100V0')
    if args.run:
        run = args.run
        if (run.parent != PROJECT / 'runs' or run.resolve() != run or run.stat().st_uid != os.getuid()
                or run.name != args.run_id + '-' + os.environ['SLURM_JOB_PARTITION']):
            raise ValueError('unexpected acceptance run directory')
        config = json.loads((run / 'request.json').read_text())
        identity = config['identity']
        if (os.environ['SLURM_JOB_PARTITION'] != identity['partition']
                or not os.environ.get('CUDA_VISIBLE_DEVICES') or str(args.root) != config['root']):
            raise ValueError('wrong allocated partition, GPU or installation root')
        os.environ.update(TMPDIR=str(run / 'runtime'), APPTAINER_TMPDIR=str(run / 'runtime'),
                          APPTAINER_CACHEDIR=str(run / 'cache'), OPENMM_CPU_THREADS='2')
        if args.root == Path('/'):
            command = ['/usr/bin/bash', str(PACKAGE / 'module-verify.sh'), identity['install_prefix'],
                       '/opt/modules/modulefiles/apps', str(run / 'results'), str(PACKAGE)]
        else:
            os.environ['APPTAINERENV_CUDA_VISIBLE_DEVICES'] = os.environ['CUDA_VISIBLE_DEVICES']
            os.environ['APPTAINERENV_SLURM_JOB_ID'] = os.environ['SLURM_JOB_ID']
            os.environ['APPTAINERENV_SLURM_JOB_PARTITION'] = os.environ['SLURM_JOB_PARTITION']
            prefix = identity['install_prefix']
            command = container_command(BASE, ['/usr/bin/bash', '/package/module-verify.sh', prefix,
                                        '/accept-modules', '/results', '/package'], gpu=True,
                                        extra_binds=[(args.root / prefix.lstrip('/'), prefix),
                                                     (args.root / 'opt/modules/modulefiles/apps', '/accept-modules'),
                                                     (PACKAGE, '/package')], runtime=run / 'runtime')
            index = command.index(str(BASE))
            command[index:index] = ['--bind', str(run / 'results') + ':/results:rw']
            control = PACKAGE / 'tools' if (PACKAGE / 'tools').exists() else PACKAGE.parents[1] / 'controller'
            command = wrap_command(PROJECT, run, control, command)
        subprocess.run(command, check=True)
        (run / 'results/accepted.json').write_text(json.dumps(dict(accepted=True,
            physical_install=args.root == Path('/'), root=str(args.root), identity=identity,
            job=os.environ['SLURM_JOB_ID'], node=os.uname().nodename)) + '\n')
        return
    subprocess.run(['/usr/bin/python3', str(PACKAGE / 'install.py'), '--verify', '--root', str(args.root)], check=True)
    release = json.loads((PACKAGE / 'release.json').read_text())
    for row in release['deliveries']:
        identity = row['identity']
        run = PROJECT / 'runs' / (args.run_id + '-' + identity['partition'])
        run.mkdir(mode=0o700)
        for name in ('runtime', 'cache', 'results'):
            private_scratch(run / name)
        (run / 'request.json').write_text(json.dumps(dict(identity=identity, root=str(args.root))) + '\n')
        argv = ['srun', '--ntasks=1', '--cpu-bind=cores', '/usr/bin/python3', str(Path(__file__).resolve()),
                '--root', str(args.root), '--run-id', args.run_id, '--run', str(run)]
        script = ['#!/usr/bin/env bash', *project_batch_directives(PROJECT, run),
                  '#SBATCH --partition=' + identity['partition'],
                  '#SBATCH --qos=' + project_qos(PROJECT, identity['target']),
                  '#SBATCH --nodes=1', '#SBATCH --ntasks=1', '#SBATCH --gpus-per-node=1',
                  '#SBATCH --time=30', '#SBATCH --export=NIL',
                  '#SBATCH --output=' + str(run / 'results/slurm-%j.log'),
                  'set -euo pipefail', 'export PATH=/usr/bin:/bin SLURM_EXPORT_ENV=ALL', shlex.join(argv)]
        (run / 'job.sbatch').write_text('\n'.join(script) + '\n')
        job = subprocess.check_output(['sbatch', '--parsable', str(run / 'job.sbatch')], text=True).strip().split(';')[0]
        (run / 'job.id').write_text(job + '\n')
        print(json.dumps(dict(job=job, partition=identity['partition'], run=str(run))))


if __name__ == '__main__':
    main()
