#!/usr/bin/env python3
"""Repackage a completed private qualification with shared, read-only access modes."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
sys.dont_write_bytecode=True
import build
from inventory import inventory, check_permissions


def submit(args):
    source=args.source.resolve(strict=True)
    receipt=(source/'job.id').read_text().strip()
    state=subprocess.check_output(['sacct','-n','-X','-j',receipt,'--format=State,ExitCode','-P'],text=True).strip()
    if state != 'COMPLETED|0:0':
        raise ValueError('source job must finish first: '+state)
    record=json.loads((source/'results/completed.json').read_text())
    if record['accepted'] is not True:
        raise ValueError('source qualification failed')
    if not args.run_id.replace('-','').isalnum():
        raise ValueError('unsafe run id')
    run=build.PROJECT/'runs'/args.run_id
    run.mkdir(mode=0o700)
    for name in ('results','runtime','apptainer-cache'):
        (run/name).mkdir()
    build.private_scratch(run/'runtime');build.private_scratch(run/'apptainer-cache')
    request=dict(input=record['request']['input'],source=str(source),source_record_sha256=build.digest(source/'results/completed.json'),recipe_files=build.files())
    build.write(run/'request.json',request)
    script=run/'job.sbatch'
    script.write_text('\n'.join(['#!/usr/bin/env bash','#SBATCH --job-name=lean436-shareable',
      '#SBATCH --account=proj-sai-hpc-software','#SBATCH --partition=DSPRHBM','#SBATCH --qos=rush-cpu',
      '#SBATCH --nodes=1','#SBATCH --ntasks=1','#SBATCH --cpus-per-task=8','#SBATCH --mem=32G',
      '#SBATCH --time=120','#SBATCH --export=NIL','#SBATCH --chdir='+str(run),
      '#SBATCH --output='+str(run/'results/slurm-%j.log'),'set -euo pipefail',
      'export PATH=/usr/bin:/bin SLURM_EXPORT_ENV=ALL',
      shlex.join(['srun','-n1','-c8','--cpu-bind=cores','python3','-B',str(Path(__file__).resolve()),'run',str(run)])])+'\n')
    build.write(run/'submission-intent.json',dict(script_sha256=build.digest(script)))
    result=subprocess.run(['sbatch','--parsable',str(script)],text=True,capture_output=True)
    (run/'submission.txt').write_text(result.stdout+result.stderr)
    result.check_returncode();job=result.stdout.strip().split(';')[0]
    if not job.isdecimal():
        raise ValueError('ambiguous submission')
    (run/'job.id').write_text(job+'\n')
    print(json.dumps(dict(job=job,run=str(run))))


def run_job(run):
    run=run.resolve(strict=True)
    if run.parent != build.PROJECT/'runs' or os.environ.get('SLURM_JOB_PARTITION')!='DSPRHBM':
        raise ValueError('wrong allocation')
    request=json.loads((run/'request.json').read_text())
    source=Path(request['source'])
    if request['recipe_files'] != build.files() or request['source_record_sha256'] != build.digest(source/'results/completed.json'):
        raise ValueError('frozen input changed')
    record=json.loads((source/'results/completed.json').read_text())
    image=Path(record['image'])
    if build.digest(image)!=record['image_sha256']:
        raise ValueError('source SIF changed')
    listing=subprocess.check_output([str(build.APPTAINER),'sif','list',str(image)],text=True)
    offsets=[int(line.split('|')[3].strip().split('-')[0]) for line in listing.splitlines() if 'FS (Squashfs/*System/amd64)' in line]
    if len(offsets)!=1: raise ValueError('ambiguous image')
    root=run/'sif-root'
    build.call(['unsquashfs','-no-progress','-processors','4','-no-xattrs','-offset',str(offsets[0]),'-d',root,image])
    prefix=root/build.PREFIX.lstrip('/')
    rows=json.loads((source/'results/payload.json').read_text())
    if inventory(prefix)!=rows: raise ValueError('source export differs')
    build.call(['chmod','-R','a+rX,go-w',prefix])
    check_permissions(prefix)
    if inventory(prefix)!=rows: raise ValueError('content changed during normalization')
    for name in ('payload.json','cpu.json'):
        shutil.copy2(source/'results'/name,run/'results'/name)
    squash=run/'final.squashfs'
    build.call(['mksquashfs',root,squash,'-noappend','-all-root','-no-xattrs','-processors','8','-comp','zstd','-Xcompression-level','3','-no-progress'])
    final=run/'lean-4.36.0-mathlib-DSPRHBM.sif'
    build.call([build.APPTAINER,'sif','new',final])
    build.call([build.APPTAINER,'sif','add','--datatype','4','--partfs','1','--parttype','2','--partarch','2','--groupid','1',final,squash])
    final.chmod(0o444)
    os.environ.update(TMPDIR=str(run/'runtime'),APPTAINER_TMPDIR=str(run/'runtime'),APPTAINER_CACHEDIR=str(run/'apptainer-cache'))
    build.call(build.container(run,request,['/usr/bin/bash','/recipe/verify.sh',build.PREFIX,'/runtime/sif-test'],image=final,runtime=True))
    build.call(['bash',build.PACKAGE/'verify.sh',prefix,run/'native-test'])
    if inventory(prefix)!=rows: raise ValueError('native use changed installation')
    build.write(run/'results/completed.json',dict(accepted=True,job=os.environ['SLURM_JOB_ID'],image=str(final),
        image_sha256=build.digest(final),prefix=build.PREFIX,node=os.uname().nodename,
        routes=['overlay','readonly-sif-offline','exported-native'],request=request,
        inherited_overlay_record=record,permission_policy='all users read/traverse; no group/other writes'))
    package=run/'administrator'
    build.call(['python3','-B',build.PACKAGE/'prepare-package.py',run,package])
    build.call(['python3','-B',build.PACKAGE/'private-rehearsal.py',package,run/'admin-rehearsal'])
    if build.files()!=request['recipe_files']: raise ValueError('recipe changed')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    p=sub.add_parser('submit');p.add_argument('--source',type=Path,required=True);p.add_argument('--run-id',required=True)
    sub.add_parser('run').add_argument('run',type=Path)
    args=parser.parse_args()
    submit(args) if args.action=='submit' else run_job(args.run)
