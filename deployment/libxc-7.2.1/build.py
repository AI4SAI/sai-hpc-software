#!/usr/bin/env python3
"""Compile Libxc at its final prefix inside a managed overlay and qualify its SIF."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[2]
PACKAGE = Path(__file__).resolve().parent
CONTROL = REPO/'controller'
sys.path.insert(0, str(CONTROL))
from cp2k_image_driver import APPTAINER, wrap_command
from remote_controller import SAI_PROJECT_ROOT, container_command, private_scratch, safe_name
from source_cache import checksum
from inventory import inventory

LOCK = json.loads((PACKAGE/'lock.json').read_text())
PROJECT = SAI_PROJECT_ROOT


def write(path, value):
    Path(path).write_text(json.dumps(value, sort_keys=True, indent=2)+'\n')


def execute(argv, **kwargs):
    print('+ '+shlex.join(map(str, argv)), flush=True)
    return subprocess.run(list(map(str, argv)), check=True, **kwargs)


def recipe_files():
    paths = [p for p in PACKAGE.iterdir() if p.is_file()]
    paths += [p for p in CONTROL.iterdir() if p.suffix in ('.py','.sh')]
    return {str(p.relative_to(REPO)): checksum(p) for p in sorted(paths)}


def source_inputs(source, test_env):
    archive = source/LOCK['source_file']
    if checksum(archive) != LOCK['source_sha256']:
        raise ValueError('source archive differs from lock.json')
    if checksum(LOCK['base_image']) != LOCK['base_sha256']:
        raise ValueError('base SIF differs from lock.json')
    freeze = subprocess.check_output([str(test_env/'bin/python'), '-m', 'pip', 'freeze'], text=True)
    expected = (PACKAGE/'test-requirements.txt').read_text().splitlines()
    if sorted(freeze.splitlines(), key=str.lower) != sorted(expected, key=str.lower):
        raise ValueError('test environment differs from test-requirements.txt')
    return freeze


def submit(args):
    partition = args.partition
    gpu = partition != 'DSPRHBM'
    jobs = args.jobs if args.jobs is not None else (1 if gpu else 3)
    if not 1 <= jobs <= (3 * args.gpus if gpu else 3):
        raise ValueError('compiler count exceeds the bounded memory budget')
    run = PROJECT/'runs'/safe_name(args.run_id+'-'+partition)
    source = args.input.resolve(strict=True)
    test_env = args.test_env.resolve(strict=True)
    freeze = source_inputs(source, test_env)
    files = recipe_files()
    request = {'partition':partition, 'prefix':LOCK['prefix']+'/'+partition,
               'lock':LOCK, 'recipe':str(REPO), 'recipe_files':files,
               'recipe_sha256':hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
               'input':str(source), 'test_env':str(test_env), 'test_environment':freeze,
               'build_jobs':jobs}
    run.mkdir(mode=0o700)
    for name in ['input','results','runtime','apptainer-cache']:
        (run/name).mkdir()
    private_scratch(run/'runtime')
    private_scratch(run/'apptainer-cache')
    write(run/'input/request.json', request)
    qos = 'flood-1o2gpu' if gpu else 'rush-cpu'
    lines = ['#!/usr/bin/env bash', '#SBATCH --job-name=libxc721-sif-'+partition,
             '#SBATCH --account=proj-sai-hpc-software', '#SBATCH --partition='+partition,
             '#SBATCH --qos='+qos, '#SBATCH --nodes=1', '#SBATCH --ntasks=1',
             '#SBATCH --time='+('240' if gpu else '180'), '#SBATCH --export=NIL',
             '#SBATCH --output='+str(run/'results/slurm-%j.log'),
             '#SBATCH --chdir='+str(run)]
    lines += ['#SBATCH --gpus-per-node='+str(args.gpus)] if gpu else ['#SBATCH --cpus-per-task=8','#SBATCH --mem=16G']
    if args.exclude:
        lines += ['#SBATCH --exclude='+safe_name(args.exclude)]
    lines += ['set -euo pipefail', 'export PATH=/usr/bin:/bin SLURM_EXPORT_ENV=ALL',
              shlex.join(['srun','--ntasks=1','--cpus-per-task='+str(6*args.gpus if gpu else 8),'--cpu-bind=cores','/usr/bin/python3',
                          str(PACKAGE/'build.py'),'run',str(run)])]
    (run/'job.sbatch').write_text('\n'.join(lines)+'\n')
    job = subprocess.check_output(['sbatch','--parsable',str(run/'job.sbatch')],text=True).strip().split(';')[0]
    (run/'job.id').write_text(job+'\n')
    print(json.dumps({'job':job,'run':str(run),'prefix':request['prefix']}))


def container(run, request, payload, *, image=None, overlay=None, runtime=False):
    image = image or Path(LOCK['base_image'])
    command = container_command(image, payload, overlay=overlay, control=CONTROL,
        jobs=request.get('build_jobs',3 if request['partition']=='DSPRHBM' else 1),
        gpu=request['partition']!='DSPRHBM', runtime=run/'runtime' if runtime else None,
        extra_binds=[(PACKAGE,'/recipe'), (Path(request['input']),'/input/fixed'),
                     (run/'input','/input/job'),(Path(request['test_env']),'/test-env')])
    # A broad /opt/devtools bind would hide the final-prefix installation.
    broad = '/opt/devtools:/opt/devtools:ro'
    index = command.index(broad)
    del command[index-1:index+1]
    index = command.index(str(image))
    additions = []
    for path in [LOCK['gcc'],LOCK['cuda'],LOCK['nvhpc']]:
        additions += ['--bind',path+':'+path+':ro']
    additions += ['--bind',str(run/'results')+':/results:rw']
    command[index:index] = additions
    return wrap_command(PROJECT, run, CONTROL, command)


def extract(image, digest, prefix, destination):
    if checksum(image) != digest:
        raise ValueError('SIF checksum mismatch')
    metadata = subprocess.check_output([str(APPTAINER),'sif','list',str(image)],text=True)
    offsets = []
    for line in metadata.splitlines():
        if 'FS (Squashfs/*System/amd64)' in line:
            offsets.append(int(line.split('|')[3].strip().split('-')[0]))
    if len(offsets) != 1 or destination.exists():
        raise ValueError('ambiguous SIF partition or existing export directory')
    execute(['unsquashfs','-no-progress','-processors','2','-no-xattrs',
             '-offset',str(offsets[0]),'-d',str(destination),str(image),prefix.lstrip('/')])
    return destination/prefix.lstrip('/')


def setup_run(run, *, require_original_recipe=True):
    run = run.resolve(strict=True)
    if run.parent != PROJECT/'runs' or run.stat().st_uid != os.getuid():
        raise ValueError('unexpected run directory')
    request = json.loads((run/'input/request.json').read_text())
    if request['lock'] != LOCK or (require_original_recipe and request['recipe_files'] != recipe_files()):
        raise ValueError('recipe changed after submission; use a frozen snapshot')
    if request['partition'] != os.environ.get('SLURM_JOB_PARTITION'):
        raise ValueError('wrong compute partition')
    source_inputs(Path(request['input']),Path(request['test_env']))
    for key in ['APPTAINER_BIND','APPTAINER_BINDPATH','SINGULARITY_BIND','SINGULARITY_BINDPATH','PYTHONPATH','PYTHONHOME','LD_PRELOAD']:
        os.environ.pop(key,None)
    for key,value in {'TMPDIR':str(run/'runtime'), 'APPTAINER_TMPDIR':str(run/'runtime'),
                      'APPTAINER_CACHEDIR':str(run/'apptainer-cache')}.items():
        os.environ[key]=value
    if request['partition']!='DSPRHBM':
        os.environ['APPTAINERENV_CUDA_VISIBLE_DEVICES']=os.environ['CUDA_VISIBLE_DEVICES']
    return run, request


def qualify_image(run, request, image, digest):
    if checksum(image)!=digest:
        raise ValueError('SIF changed before qualification')
    if (run/'results/build-accept/PASS').read_text().strip()!='PASS':
        raise ValueError('build acceptance missing')
    cpu=json.loads(subprocess.check_output(['lscpu','-J'],text=True))
    built_cpu=json.loads((run/'results/cpu.json').read_text())
    model=lambda info: next(x['data'] for x in info['lscpu'] if x['field']=='Model name:')
    if model(cpu)!=model(built_cpu):
        raise ValueError('qualification CPU differs from native build')
    files=recipe_files()
    phase='qualification-'+os.environ['SLURM_JOB_ID']
    results=run/'results'/phase
    results.mkdir(exist_ok=False)
    execute(container(run,request,['bash','/recipe/verify.sh',request['prefix'],
                     '/results/'+phase+'/sif-accept','/runtime/'+phase,'/test-env/bin/python3'],
                     image=image,runtime=True))
    exported=extract(image,digest,request['prefix'],run/('exported-'+phase))
    expected=json.loads((run/'results/payload.json').read_text())
    if inventory(exported)!=expected:
        raise ValueError('exported content differs from the compiled installation')
    execute(['bash',PACKAGE/'verify.sh',exported,results/'native-accept',run/('native-'+phase),
             Path(request['test_env'])/'bin/python3'])
    if recipe_files()!=files:
        raise ValueError('qualification recipe changed during execution')
    write(run/'results/completed.json',{'accepted':True,'request':request,
          'image':str(image),'image_sha256':digest,'job':os.environ['SLURM_JOB_ID'],
          'build_job':(run/'job.id').read_text().strip(),
          'acceptance_results':phase,'qualification_recipe':files,
          'node':os.uname().nodename,'routes':['overlay-build','sif','exported-native']})


def qualify_existing(run):
    run,request=setup_run(run,require_original_recipe=False)
    job=(run/'job.id').read_text().strip()
    state=subprocess.check_output(['sacct','-X','-j',job,'-nP','--format=State'],text=True).strip()
    if state not in {'COMPLETED','FAILED','TIMEOUT','OUT_OF_MEMORY'}:
        raise ValueError('original build must have terminated: '+state)
    artifact=json.loads((run/'results/artifact.json').read_text())
    if artifact['prefix']!=request['prefix']:
        raise ValueError('artifact prefix mismatch')
    qualify_image(run,request,Path(artifact['path']),artifact['sha256'])


def check_recovery(original, request, *, unfinished=False):
    job=(original/'job.id').read_text().strip()
    state=subprocess.check_output(['sacct','-X','-j',job,'-nP','--format=State'],text=True).strip()
    if state.split()[0] not in {'COMPLETED','FAILED','TIMEOUT','OUT_OF_MEMORY','CANCELLED'}:
        raise ValueError('original build must have terminated: '+state)
    cpu=json.loads(subprocess.check_output(['lscpu','-J'],text=True))
    built=json.loads((original/'results/cpu.json').read_text())
    model=lambda info: next(x['data'] for x in info['lscpu'] if x['field']=='Model name:')
    if model(cpu)!=model(built):
        raise ValueError('recovery CPU differs from native build')
    if unfinished and (original/'results/completed.json').exists():
        raise ValueError('original already qualified; do not rebuild')
    backends=['cpu'] if unfinished or request['partition']=='DSPRHBM' else ['cpu','cuda']
    for backend in backends:
        cases=ET.parse(original/'results'/(backend+'-ctest.xml')).getroot().findall('.//testcase')
        if not cases or any(c.find('failure') is not None or c.find('error') is not None
                            or c.find('skipped') is not None or c.get('status')=='notrun' for c in cases):
            raise ValueError('original upstream tests did not all pass: '+backend)
        if not (original/'results'/(backend+'-CMakeCache.txt')).is_file():
            raise ValueError('original completed build configuration missing: '+backend)
    return job


def resume_overlay(original, run_id, jobs):
    if not 1 <= jobs <= 6:
        raise ValueError('resume compiler count must be between 1 and 6')
    original,request=setup_run(original,require_original_recipe=False)
    if request['partition']=='DSPRHBM':
        raise ValueError('incremental resume is for an unfinished CUDA build')
    with (original/'.libxc-recovery.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        job=check_recovery(original,request,unfinished=True)
        run=PROJECT/'runs'/safe_name(run_id+'-'+request['partition'])
        run.mkdir(mode=0o700)
        for name in ['input','results','runtime','apptainer-cache']:
            (run/name).mkdir()
        private_scratch(run/'runtime')
        private_scratch(run/'apptainer-cache')
        execute(['cp','--reflink=auto','--sparse=always',original/'work.ext3',run/'work.ext3'])
        execute(['cp','-a',str(original/'results')+'/.',run/'results/original'])
        for name in ['cpu.json','cpu-ctest.xml','cpu-ctest.log','cpu-CMakeCache.txt',
                     'gcc-native.txt','gcc-version.txt','gfortran-version.txt','nvcc-version.txt']:
            execute(['cp',original/'results'/name,run/'results'/name])
        files=recipe_files()
        request=dict(request,build_jobs=jobs,resume={'original_run':str(original),
                     'original_build_job':job,'job':os.environ['SLURM_JOB_ID'],'recipe_files':files})
        write(run/'input/request.json',request)
        (run/'job.id').write_text(os.environ['SLURM_JOB_ID']+'\n')
        run,request=setup_run(run,require_original_recipe=False)
        execute(container(run,request,['bash','/recipe/entry.sh','resume-build'],overlay=run/'work.ext3'))
        pack_image(run,request)
        if recipe_files()!=files:
            raise ValueError('resume recipe changed during execution')


def recover_overlay(original, run_id):
    original,request=setup_run(original,require_original_recipe=False)
    with (original/'.libxc-recovery.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        job=check_recovery(original,request)
        run=PROJECT/'runs'/safe_name(run_id+'-'+request['partition'])
        run.mkdir(mode=0o700)
        for name in ['input','results','runtime','apptainer-cache']:
            (run/name).mkdir()
        private_scratch(run/'runtime')
        private_scratch(run/'apptainer-cache')
        # The original overlay, receipts and failed tests remain untouched.
        execute(['cp','--reflink=auto','--sparse=always',original/'work.ext3',run/'work.ext3'])
        execute(['cp','-a',str(original/'results')+'/.',run/'results/original'])
        execute(['cp',original/'results/cpu.json',run/'results/cpu.json'])
        for backend in (['cpu'] if request['partition']=='DSPRHBM' else ['cpu','cuda']):
            for suffix in ['-ctest.xml','-CMakeCache.txt']:
                execute(['cp',original/'results'/(backend+suffix),run/'results'/(backend+suffix)])
        files=recipe_files()
        request=dict(request,recovery={'original_run':str(original),'original_build_job':job,
                     'job':os.environ['SLURM_JOB_ID'],'recipe_files':files})
        write(run/'input/request.json',request)
        (run/'job.id').write_text(os.environ['SLURM_JOB_ID']+'\n')
        run,request=setup_run(run,require_original_recipe=False)
        execute(container(run,request,['bash','/recipe/entry.sh','verify-installed'],overlay=run/'work.ext3'))
        pack_image(run,request)
        if recipe_files()!=files:
            raise ValueError('recovery recipe changed during execution')


def run_build(run):
    run,request=setup_run(run)
    overlay=run/'work.ext3'
    execute([APPTAINER,'overlay','create','--fakeroot','--sparse','--size','12288',overlay])
    execute(container(run,request,['bash','/recipe/entry.sh','build'],overlay=overlay))
    pack_image(run,request)


def pack_image(run,request):
    overlay=run/'work.ext3'
    execute(container(run,request,['bash','/recipe/entry.sh','pack'],overlay=overlay))
    squashfs=run/'final.squashfs'
    with squashfs.open('xb') as stream:
        execute(container(run,request,['/usr/bin/cat','/workspace/final.squashfs'],overlay=str(overlay)+':ro'),stdout=stream)
    image=run/('libxc-7.2.1-'+request['partition']+'.sif')
    execute([APPTAINER,'sif','new',image])
    execute([APPTAINER,'sif','add','--datatype','4','--partfs','1','--parttype','2','--partarch','2','--groupid','1',image,squashfs])
    image.chmod(0o444)
    digest=checksum(image)
    write(run/'results/artifact.json',{'path':str(image),'sha256':digest,'prefix':request['prefix']})
    qualify_image(run,request,image,digest)
    # Keep the overlay and every failed phase for reproducibility and diagnosis.


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    submit_parser=sub.add_parser('submit')
    submit_parser.add_argument('--run-id',required=True)
    submit_parser.add_argument('--partition',choices=LOCK['partitions'],required=True)
    submit_parser.add_argument('--input',type=Path,required=True)
    submit_parser.add_argument('--test-env',type=Path,required=True)
    submit_parser.add_argument('--gpus',type=int,choices=(1,2),default=1)
    submit_parser.add_argument('--jobs',type=int)
    submit_parser.add_argument('--exclude',help='exclude a known unhealthy node')
    sub.add_parser('run').add_argument('run',type=Path)
    sub.add_parser('qualify',help='retest an already built SIF inside a matching Slurm allocation').add_argument('run',type=Path)
    recovery=sub.add_parser('recover',help='qualify and pack a completed build in a private copy of its overlay')
    recovery.add_argument('run',type=Path)
    recovery.add_argument('--run-id',required=True)
    resume=sub.add_parser('resume',help='continue an unfinished CUDA build in a private overlay copy')
    resume.add_argument('run',type=Path)
    resume.add_argument('--run-id',required=True)
    resume.add_argument('--jobs',type=int,default=6)
    args=parser.parse_args()
    if args.action=='submit': submit(args)
    elif args.action=='qualify': qualify_existing(args.run)
    elif args.action=='recover': recover_overlay(args.run,args.run_id)
    elif args.action=='resume': resume_overlay(args.run,args.run_id,args.jobs)
    else: run_build(args.run)
