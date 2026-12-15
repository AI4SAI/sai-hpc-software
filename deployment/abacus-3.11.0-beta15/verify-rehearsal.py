#!/usr/bin/env python3
"""Independently verify completed private native installation jobs."""
import json
import math
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
import install as deployment


def main():
    package = deployment.PACKAGE
    root = package.parent / (package.name + '-rehearsal')
    release = deployment.load_release()
    deployment.preflight(release, package, root / 'physical', installed=True)
    results = {}
    for delivery in release['deliveries']:
        partition = delivery['partition']
        output = root / partition
        job = (output / 'job.id').read_text().strip()
        deployment.require(job.isdecimal(), 'invalid job id')
        rows = subprocess.check_output(['sacct', '-X', '-n', '-P', '-j', job,
            '--format=JobIDRaw,State,ExitCode'], text=True).splitlines()
        row = next(row.split('|') for row in rows if row.startswith(job + '|'))
        deployment.require(row[1:3] == ['COMPLETED', '0:0'], 'not complete: ' + partition + ' ' + row[1])
        request = json.loads((output / 'request.json').read_text())
        result = json.loads((output / 'result.json').read_text())
        deployment.require(request['script_sha256'] == deployment.digest(package / 'private-rehearsal.py') and
            request['release_sha256'] == deployment.digest(package / 'release.json') and
            result['image_sha256'] == delivery['image_sha256'] and result['job'] == job and
            result['verified'] is True and result['partition'] == partition, 'identity changed')
        deployment.require((output / 'module-unloaded.txt').read_text().strip() == 'PASS', 'module unload failed')
        deployment.require(result['ldd_sha256'] == deployment.digest(output / 'ldd.txt'), 'loader evidence changed')
        deployment.require(set(result['cases']) == set(request['reference']['cases']), 'incomplete native cases')
        for name, case in request['reference']['cases'].items():
            folder = output / 'cases' / name
            for relative, spec in case['inputs'].items():
                deployment.require(deployment.digest(folder / relative) == spec['sha256'], 'input changed')
            logs = list(folder.glob('OUT.*/running_scf.log'))
            deployment.require(len(logs) == 1, 'missing SCF')
            text = logs[0].read_text()
            energies = re.findall(r'FINAL_ETOT_IS\s+([-+0-9.eE]+)', text)
            deployment.require(bool(energies) and '#SCF IS CONVERGED#' in text, 'not converged')
            energy = float(energies[-1])
            deployment.require(math.isfinite(energy) and abs(energy-case['energy_ev']) <= 1e-5 and
                energy == result['cases'][name]['energy_ev'] and
                deployment.digest(logs[0]) == result['cases'][name]['running_sha256'] and
                deployment.digest(folder / 'native.log') == result['cases'][name]['stdout_sha256'],
                'native result differs: ' + name)
        results[partition] = dict(job=job, verified=True, cases=result['cases'], nodes=result['nodes'],
            result_sha256=deployment.digest(output / 'result.json'))
    report = dict(release_sha256=deployment.digest(package / 'release.json'), verified=True,
                  partitions=results, pending_partitions=release['pending_partitions'])
    destination = package / 'private-install-acceptance.json'
    if destination.exists():
        deployment.require(json.loads(destination.read_text()) == report, 'existing acceptance differs')
    else:
        with destination.open('x') as stream:
            json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False); stream.write('\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
