#!/usr/bin/env python3
"""One afterok XC qualification per build; preserve ambiguous receipts."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
from verify_xc import validate_selection


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('build_run', type=Path)
    parser.add_argument('--retry-after', type=int, help='retry only a confirmed failed/cancelled XC job')
    args = parser.parse_args()
    build = args.build_run.resolve()
    root = Path('/org/org-open-sai/proj-sai-hpc-software')
    if build.parent != root / 'runs':
        raise ValueError('unexpected build path')
    request = json.loads((build / 'request.json').read_text())
    validate_selection(request['identity'])
    partition = request['identity']['partition']
    if partition not in ('4V100', '16V100', '8V100V0'):
        raise ValueError('GPU XC validation requires a qualified GPU target')
    previous = (build / 'job.id').read_text().strip()
    if not previous.isdecimal():
        raise ValueError('invalid build job receipt')
    build_rows = subprocess.check_output(['sacct', '-X', '-n', '-P', '-j', previous,
                                          '-o', 'JobIDRaw,State,ExitCode'], text=True).splitlines()
    build_row = next(row.split('|') for row in build_rows if row.startswith(previous + '|'))
    if build_row[1] == 'COMPLETED' and build_row[2] == '0:0':
        dependency = []
    elif build_row[1] in ('RUNNING', 'PENDING', 'COMPLETING'):
        dependency = ['#SBATCH --dependency=afterok:' + previous]
    else:
        raise ValueError('build is not running or successfully completed')
    task = root / 'runtime-tests' / (build.name + '-xc')
    if args.retry_after:
        candidates = [task, *task.parent.glob(task.name + '-after-*')]
        matches = [p for p in candidates if (p / 'job.id').is_file()
                   and (p / 'job.id').read_text().strip() == str(args.retry_after)]
        if len(matches) != 1:
            raise ValueError('retry does not name this build qualification')
        rows = subprocess.check_output(['sacct', '-X', '-n', '-P', '-j', str(args.retry_after),
                                        '-o', 'JobIDRaw,State,ExitCode'], text=True).splitlines()
        state = next(row.split('|')[1].split()[0] for row in rows if row.startswith(str(args.retry_after) + '|'))
        if state not in ('FAILED', 'CANCELLED', 'TIMEOUT', 'OUT_OF_MEMORY', 'NODE_FAIL'):
            raise ValueError('previous qualification has not failed or been cancelled')
        task = task.with_name(task.name + '-after-' + str(args.retry_after))
    task.mkdir(exist_ok=True)
    with (task / 'submit.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (task / 'submission-intent.json').exists():
            raise ValueError('qualification already claimed; inspect the receipt and queue')
        q = shlex.quote
        recipe = Path(__file__).resolve().parent
        lines = ['#!/bin/bash', '#SBATCH --job-name=abacus-b15-xc-' + partition,
                 '#SBATCH --account=proj-sai-hpc-software', '#SBATCH --partition=' + partition,
                 '#SBATCH --qos=' + ('flood-1o2gpu' if partition == '16V100' else 'rush-1o2gpu'),
                 '#SBATCH --nodes=1', '#SBATCH --ntasks=1', '#SBATCH --gpus-per-node=1',
                 '#SBATCH --time=60', *dependency,
                 '#SBATCH --kill-on-invalid-dep=yes', '#SBATCH --export=NIL',
                 '#SBATCH --chdir=' + str(task), '#SBATCH --output=' + str(task / 'slurm-%j.log'),
                 'set -eo pipefail', 'umask 077',
                 'export PATH=/usr/local/bin:/usr/bin:/bin',
                 'source /etc/profile.d/lmod.sh',
                 'module --ignore_cache load apptainer/1.4.4',
                 'export SAI_SOFTWARE_ROOT=' + q(str(root)),
                 'mkdir -p apptainer-tmp apptainer-cache',
                 'export APPTAINER_TMPDIR=' + q(str(task / 'apptainer-tmp')),
                 'export APPTAINER_CACHEDIR=' + q(str(task / 'apptainer-cache')),
                 'python3 ' + q(str(Path(request['controller']) / 'software_controller.py')) +
                 ' monitor ' + q(build.name) + ' --timeout 60 --interval 5',
                 'artifact=$(cat ' + q(str(build / 'artifact.path')) + ')',
                 'python3 ' + q(str(recipe / 'verify_xc.py')) + ' "$artifact" ' + q(str(task / 'result'))]
        script = task / 'job.sbatch'
        script.write_text('\n'.join(lines) + '\n')
        subprocess.run(['bash', '-n', str(script)], check=True)
        subprocess.run(['sbatch', '--test-only', str(script)], check=True)
        (task / 'submission-intent.json').write_text(json.dumps(dict(
            build=str(build), recipe=str(recipe), identity=request['identity'],
            deployment=request['identity'].get('deployment', 'historical-0c1edb01046c'))) + '\n')
        job = subprocess.check_output(['sbatch', '--parsable', str(script)], text=True).strip().split(';')[0]
        if not job.isdecimal():
            raise ValueError('ambiguous sbatch receipt; reconcile before retry')
        (task / 'job.id').write_text(job + '\n')
        print(job, task)


if __name__ == '__main__':
    main()
