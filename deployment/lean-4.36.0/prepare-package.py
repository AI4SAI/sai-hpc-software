#!/usr/bin/env python3
"""Package only a successfully qualified SIF for administrator extraction."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

HERE = Path(__file__).resolve().parent

def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    record = json.loads((args.run / 'results/completed.json').read_text())
    if record['accepted'] is not True or set(record['routes']) != {'overlay','readonly-sif-offline','exported-native'}:
        raise ValueError('qualification incomplete')
    image = Path(record['image'])
    if digest(image) != record['image_sha256']:
        raise ValueError('image changed')
    args.output.mkdir(mode=0o755)
    for name in ('install.py','install.sh','inventory.py','verify.sh','4.36.0-dsprhbm'):
        shutil.copy2(HERE/name, args.output/name)
    for name in ('completed.json','payload.json','cpu.json'):
        shutil.copy2(args.run/'results'/name, args.output/name)
    subprocess.run(['cp','--reflink=auto',str(image),str(args.output/image.name)],check=True)
    files = {name:digest(args.output/name) for name in ('completed.json','payload.json','4.36.0-dsprhbm')}
    release = dict(version='4.36.0', partition='DSPRHBM', prefix=record['prefix'],
                   accepted=True,image_sha256=record['image_sha256'],files=files)
    (args.output/'release.json').write_text(json.dumps(release,indent=2)+'\n')
    (args.output/'SHA256SUMS').write_text(''.join(digest(p)+'  '+p.name+'\n'
         for p in sorted(args.output.iterdir()) if p.is_file()))
    print(args.output)

if __name__ == '__main__':
    main()
