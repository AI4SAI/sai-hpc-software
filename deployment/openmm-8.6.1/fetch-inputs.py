#!/usr/bin/env python3
"""Fetch a verified bare source repository and the sole missing build dependency."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    lock = json.loads(Path(__file__).with_name('lock.json').read_text())
    args.destination.mkdir(parents=True, exist_ok=False)
    repository = args.destination / 'repository'
    subprocess.run(['git', 'init', '--bare', str(repository)], check=True)
    subprocess.run(['git', '-C', str(repository), '-c', 'core.hooksPath=/dev/null', 'fetch', '--depth=1',
                    'https://github.com/openmm/openmm.git', 'refs/tags/8.6.1:refs/tags/8.6.1'], check=True)
    sha = subprocess.check_output(['git', '-C', str(repository), 'rev-parse', 'refs/tags/8.6.1^{commit}'], text=True).strip()
    if sha != lock['source_sha']:
        raise ValueError('upstream tag changed')
    with urllib.request.urlopen(lock['cython_url']) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != lock['cython_sha256']:
        raise ValueError('Cython artifact checksum changed')
    (args.destination / lock['cython_file']).write_bytes(data)
    print(args.destination)


if __name__ == '__main__':
    main()
