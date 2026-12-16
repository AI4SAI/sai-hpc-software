#!/usr/bin/env python3
"""Exercise the exact admin installer under a private root, then load its module."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def call(args, **kwargs):
    subprocess.run(list(map(str,args)),check=True,**kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package',type=Path)
    parser.add_argument('work',type=Path)
    args = parser.parse_args()
    if os.environ.get('SLURM_JOB_PARTITION') != 'DSPRHBM':
        raise ValueError('must run in a DSPRHBM allocation')
    package=args.package.resolve(strict=True)
    work=args.work.absolute()
    work.mkdir(mode=0o755)
    root=work/'physical'
    root.mkdir()
    for action in ('--check','--install','--verify','--install'):
        call(['bash',package/'install.sh',action,'--private-root',root])
    prefix=root/'opt/apps/lean/4.36.0/DSPRHBM'
    module=root/'opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm'
    modules=work/'modules/lean'
    modules.mkdir(parents=True)
    contents=module.read_text()
    if contents.count('/opt/apps/lean/4.36.0/DSPRHBM') != 1:
        raise ValueError('unexpected module prefix')
    (modules/'4.36.0-dsprhbm').write_text(contents.replace('/opt/apps/lean/4.36.0/DSPRHBM',str(prefix)))
    script=work/'check-module.sh'
    script.write_text('''#!/usr/bin/env bash
set -eo pipefail
source /etc/profile.d/lmod.sh
module use "$1/modules"
module load lean/4.36.0-dsprhbm
test "$(command -v lean)" = "$2/bin/lean"
test "$LEAN_ROOT" = "$2"
lean --version
lake --version
bash "$3/verify.sh" "$2" "$1/native-test"
module unload lean/4.36.0-dsprhbm
test -z "${LEAN_ROOT:-}"
case ":$PATH:" in *":$2/bin:"*) exit 1;; esac
''')
    with (work/'module.log').open('w') as log:
        call(['bash',script,work,prefix,package],stdout=log,stderr=subprocess.STDOUT)
    # Files stay unchanged after real use. An extra file must prevent a no-clobber install.
    marker=prefix/'.sai-installer-conflict-probe'
    marker.write_text('private rehearsal only\n')
    result=subprocess.run(['bash',str(package/'install.sh'),'--install','--private-root',str(root)],capture_output=True,text=True)
    (work/'conflict-rejected.log').write_text(result.stdout+result.stderr)
    if result.returncode == 0 or not marker.is_file():
        raise ValueError('installer did not reject conflicting existing content')
    marker.unlink()
    call(['bash',package/'install.sh','--verify','--private-root',root])
    record=dict(accepted=True,job=os.environ['SLURM_JOB_ID'],node=os.uname().nodename,
                package=str(package),private_root=str(root),module_load_unload=True,
                offline_mathlib=True,idempotent_install=True,conflict_rejected=True,
                release_sha256=hashlib.sha256((package/'release.json').read_bytes()).hexdigest())
    (work/'accepted.json').write_text(json.dumps(record,indent=2)+'\n')
    print(json.dumps(record))

if __name__=='__main__':
    main()
