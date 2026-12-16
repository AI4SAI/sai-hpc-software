#!/usr/bin/env python3
"""Administrator-triggered SIF extraction; never executes code from the image."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from inventory import inventory

APPTAINER='/opt/devtools/apptainer/1.4.4/bin/apptainer'


def checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def check_release(release):
    if release['status']!='accepted' or release['version']!='7.2.1':
        raise ValueError('unaccepted release')
    seen=set()
    allowed={'DSPRHBM','16V100','4V100','8V100V0','8A100M40','8A100M80'}
    for entry in release['entries']:
        partition=entry['partition']
        if partition not in allowed or partition in seen:
            raise ValueError('invalid or repeated partition')
        seen.add(partition)
        if entry['prefix']!='/opt/devtools/libxc/7.2.1/'+partition:
            raise ValueError('unexpected installation prefix')
        if checksum(entry['image'])!=entry['sha256']:
            raise ValueError('SIF checksum mismatch: '+entry['image'])
        backends=selected_backends(entry)
        if any(row['path'].split('/')[0] not in {b+'-gnu13' for b in backends}
               for row in entry['payload']):
            raise ValueError('payload contains an unselected backend')
    check_links(release['entries'], release.get('partition_links', {}))


def selected_backends(entry):
    default=['cpu'] if entry['partition']=='DSPRHBM' else ['cpu','cuda']
    backends=entry.get('backends',default)
    if not backends or len(set(backends))!=len(backends) or not set(backends)<=set(default):
        raise ValueError('invalid backend selection')
    return backends


def check_links(entries, aliases):
    if not aliases:
        return
    partitions={entry['partition'] for entry in entries}
    if (aliases != {'8A100M80':'8A100M40'} or '8A100M40' not in partitions
            or '8A100M80' in partitions):
        raise ValueError('invalid partition reuse: requires qualified M40 without a separate M80 build')


def module_text(entries,backend,links=None):
    links=links or {}
    check_links(entries, links)
    lines=['help([[Libxc 7.2.1, native per-partition build; C/C++, GNU Fortran 13.3;',
      'separate NVHPC 26.3 interface. MAXORDER=4; functional capabilities still apply.',
      'CUDA: SM70+SM80. Select XC_FLAGS_ON_HOST or XC_FLAGS_ON_DEVICE explicitly.',
      'GPU partitions install CUDA Libxc with both host and device execution.',
      ('8A100M80 links to the M40 directory; no independent M80 Libxc tests.' if links else ''),
      ']])', 'conflict("libxc")','local partition = os.getenv("SLURM_JOB_PARTITION")',
      'local models = {']
    for entry in entries:
        if backend not in selected_backends(entry): continue
        lines.append('  ['+json.dumps(entry['partition'])+'] = '+json.dumps(entry['cpu_model'])+',')
        for partition,target in links.items():
            if target==entry['partition']:
                lines.append('  ['+json.dumps(partition)+'] = '+json.dumps(entry['cpu_model'])+',')
    lines += ['}', 'if mode() == "load" then',
      '  if not partition or not models[partition] then LmodError("Use a supported Slurm partition.") end',
      '  local f = io.open("/proc/cpuinfo", "r")',
      '  local info = f and f:read("*a") or ""', '  if f then f:close() end',
      '  local model = info:match("model name%s*:%s*([^\\n]+)")',
      '  if model then model = model:gsub("%s+$", "") end',
      '  if model ~= models[partition] then LmodError("CPU differs from the qualified native build.") end','end',
      'local root = pathJoin("/opt/devtools/libxc/7.2.1", partition or "DSPRHBM", "'+backend+'-gnu13")',
      'pushenv("LIBXC_ROOT", root)',
      'pushenv("Libxc_DIR", pathJoin(root, "lib/cmake/Libxc"))',
      'pushenv("LIBXC_NVFORTRAN_ROOT", pathJoin(root, "fortran/nvhpc26.3"))']
    for key,rel in [('PATH','bin'),('LD_LIBRARY_PATH','lib'),('LIBRARY_PATH','lib'),('CPATH','include'),('PKG_CONFIG_PATH','lib/pkgconfig')]:
        lines.append('prepend_path('+json.dumps(key)+', pathJoin(root, '+json.dumps(rel)+'))')
    lines.append('prepend_path("LD_LIBRARY_PATH", "/opt/devtools/gcc/13.3.0/lib64")')
    if backend=='cuda':
        lines.append('prepend_path("LD_LIBRARY_PATH", "/opt/devtools/nvidia/cuda-12.4.1/lib64")')
    lines.append('prepend_path("CMAKE_PREFIX_PATH", root)')
    return '\n'.join(lines)+'\n'


def export_release(release,root):
    check_release(release)
    root=Path(root)
    if not root.is_absolute() or root.resolve()!=root:
        raise ValueError('root must be absolute without symlinks')
    modules=root/'opt/modules/modulefiles/devtools/libxc'
    backends=sorted({b for entry in release['entries'] for b in selected_backends(entry)})
    rendered={modules/('7.2.1-'+backend+'-auto.lua'):module_text(
        release['entries'],backend,release.get('partition_links')) for backend in backends}
    for path,text in rendered.items():
        if path.exists() and path.read_text()!=text:
            raise ValueError('refusing different existing module: '+str(path))
    # Preflight every existing destination before copying anything.
    for entry in release['entries']:
        target=root/entry['prefix'].lstrip('/')
        if target.is_symlink() or (target.exists() and inventory(target)!=entry['payload']):
            raise ValueError('refusing different existing installation: '+str(target))
    links={root/'opt/devtools/libxc/7.2.1'/name: target
           for name,target in release.get('partition_links',{}).items()}
    for path,target in links.items():
        if path.is_symlink():
            if path.readlink()!=Path(target):
                raise ValueError('refusing different existing partition link: '+str(path))
        elif path.exists():
            raise ValueError('refusing existing directory at partition link: '+str(path))
    for entry in release['entries']:
        target=root/entry['prefix'].lstrip('/')
        if target.exists(): continue
        listing=subprocess.check_output([APPTAINER,'sif','list',entry['image']],text=True)
        offsets=[int(line.split('|')[3].strip().split('-')[0]) for line in listing.splitlines()
                 if 'FS (Squashfs/*System/amd64)' in line]
        if len(offsets)!=1: raise ValueError('ambiguous SIF filesystem')
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.libxc721-',dir=target.parent) as temp:
            unpack=Path(temp)/'image'
            subprocess.run(['unsquashfs','-no-progress','-processors','2','-no-xattrs',
                '-offset',str(offsets[0]),'-d',str(unpack),entry['image']]+
                [entry['prefix'].lstrip('/')+'/'+b+'-gnu13' for b in selected_backends(entry)],check=True)
            payload=unpack/entry['prefix'].lstrip('/')
            if inventory(payload)!=entry['payload']: raise ValueError('export inventory differs')
            os.rename(payload,target)
        print('Exported '+str(target))
    for path,target in links.items():
        if not (path.parent/target).is_dir():
            raise ValueError('partition link target is missing')
        if not path.is_symlink():
            path.symlink_to(target,target_is_directory=True)
    modules.mkdir(parents=True,exist_ok=True)
    for path,text in rendered.items():
        if not path.exists():
            with path.open('x') as stream: stream.write(text)
            path.chmod(0o644)
    print('Modules published last. Existing default modules were not changed.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release',type=Path,default=Path(__file__).with_name('release.json'))
    parser.add_argument('--install',action='store_true',help='perform the manual administrator copy; default is check only')
    parser.add_argument('--root',type=Path,default=Path('/'),help='private trial root; public modules retain /opt paths')
    args=parser.parse_args()
    release=json.loads(args.release.read_text())
    if args.install: export_release(release,args.root)
    else:
        check_release(release)
        print('SIF checksums and installation prefixes checked; no files installed.')
