#!/usr/bin/env python3
"""Prepare a release manifest only for SIFs with completed scientific acceptance."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
from build import LOCK, PACKAGE, CONTROL, checksum, write
from export import check_links

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--run',type=Path,action='append',required=True)
parser.add_argument('--output',type=Path,required=True)
parser.add_argument('--reuse-m80',action='store_true',
                    help='owner-approved M80 reuse of qualified M40; no independent M80 test claim')
args=parser.parse_args()
entries=[]
for run in args.run:
    completed=json.loads((run/'results/completed.json').read_text())
    request=completed['request']
    if (completed['accepted'] is not True or request['lock']!=LOCK
            or completed['routes']!=['overlay-build','sif','exported-native']):
        raise ValueError('unqualified SIF: '+str(run))
    acceptance=run/'results'/completed.get('acceptance_results','')
    for phase in [run/'results/build-accept',acceptance/'sif-accept',acceptance/'native-accept']:
        if (phase/'PASS').read_text().strip()!='PASS':
            raise ValueError('missing acceptance: '+str(phase))
    state=subprocess.check_output(['sacct','-X','-j',completed['job'],'-nP','--format=JobID,State,ExitCode'],text=True).strip()
    if state!=completed['job']+'|COMPLETED|0:0':
        raise ValueError('Slurm job not successfully completed: '+state)
    if checksum(completed['image'])!=completed['image_sha256']:
        raise ValueError('SIF changed')
    cpu=json.loads((run/'results/cpu.json').read_text())
    model=next(x['data'] for x in cpu['lscpu'] if x['field']=='Model name:')
    backends=['cpu'] if request['partition']=='DSPRHBM' else ['cuda']
    payload=json.loads((run/'results/payload.json').read_text())
    payload=[row for row in payload if row['path'].split('/')[0] in {b+'-gnu13' for b in backends}]
    entries.append({'partition':request['partition'],'prefix':request['prefix'],'backends':backends,
        'cpu_model':model,'image':completed['image'],'sha256':completed['image_sha256'],
        'job':completed['job'],'recipe_sha256':request['recipe_sha256'],
        'payload':payload})
if len({e['partition'] for e in entries})!=len(entries):
    raise ValueError('duplicate partitions')
aliases={'8A100M80':'8A100M40'} if args.reuse_m80 else {}
check_links(entries,aliases)
args.output.mkdir(parents=True,exist_ok=False)
for name in ['export.py','inventory.py','README.md','README.zh.md','lock.json',
             'STATUS.md','STATUS.zh.md','verify.sh','check_grid.py','CMakeLists.txt',
             'consumer.c','consumer.f90','consumer_gpu.c','consumer_gpu.f90',
             'diagnose_ofr2.py','diagnose_interfaces.sh']:
    shutil.copy2(PACKAGE/name,args.output/name)
write(args.output/'release.json',{'version':'7.2.1','status':'accepted','entries':entries,
      'partition_links':aliases,
      'reuse_note':('M80 is a relative directory symlink to M40; no independent M80 Libxc qualification.'
                   if aliases else None),
      'installation':'manual administrator export; public /opt not installed by qualification'})
for run in args.run:
    partition=json.loads((run/'input/request.json').read_text())['partition']
    shutil.copytree(run/'results',args.output/'evidence'/partition)
with (args.output/'SHA256SUMS').open('w') as output:
    for path in sorted(args.output.rglob('*')):
        if path.is_file() and path.name!='SHA256SUMS':
            output.write(checksum(path)+'  '+str(path.relative_to(args.output))+'\n')
print(args.output)
