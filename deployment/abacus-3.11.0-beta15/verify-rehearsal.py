#!/usr/bin/env python3
"""Independently verify completed private native installation jobs."""
import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
import install as deployment


def require_same_qualification(current, previous, plan, previous_plan, reference, previous_reference,
                               module_sha, previous_module_sha):
    keys = ('partition', 'image_sha256', 'installations', 'publication_sha256', 'gpu_xc_sha256')
    deployment.require(all(current.get(key) == previous.get(key) for key in keys),
                       'inherited image or scientific evidence differs')
    deployment.require(plan == previous_plan, 'inherited runtime inventory differs')
    deployment.require(reference == previous_reference, 'inherited native reference differs')
    deployment.require(module_sha == previous_module_sha, 'inherited module differs')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inherit-package', type=Path)
    args = parser.parse_args()
    package = deployment.PACKAGE
    root = package.parent / (package.name + '-rehearsal')
    release = deployment.load_release()
    deployment.preflight(release, package, root / 'physical', installed=True)
    results = {}
    inherited = None
    if args.inherit_package:
        source = args.inherit_package.absolute()
        deployment.plain(source)
        deployment.require(source != package and source.is_relative_to(deployment.ORIGIN / 'tasks'),
                           'invalid inherited package')
        # Independently reread the old raw results using its frozen verifier before reuse.
        subprocess.run(['python3', '-B', str(source / 'verify-rehearsal.py')], check=True)
        inherited = json.loads((source / 'private-install-acceptance.json').read_text())
        old_release = json.loads((source / 'release.json').read_text())
        deployment.require(inherited['verified'] is True and
            inherited['release_sha256'] == deployment.digest(source / 'release.json'), 'old release changed')
        old_plans = {row['prefix']: row for row in json.loads((source / 'runtime-plan.json').read_text())['installations']}
        old_references = json.loads((source / 'native-reference.json').read_text())['partitions']
        new_references = json.loads((package / 'native-reference.json').read_text())['partitions']
        old_deliveries = {row['partition']: row for row in old_release['deliveries']}
        for filename in ('install.py', 'install.sh'):
            deployment.require(deployment.digest(package / filename) == deployment.digest(source / filename),
                               'installer changed since inherited qualification')
    for delivery in release['deliveries']:
        partition = delivery['partition']
        output = root / partition
        if inherited is not None and partition in inherited['partitions']:
            spec, = delivery['installations']
            require_same_qualification(delivery, old_deliveries[partition],
                deployment.runtime_plan(release)[spec['prefix']], old_plans[spec['prefix']],
                new_references[partition], old_references[partition],
                deployment.digest(package / deployment.MODULE.name), deployment.digest(source / deployment.MODULE.name))
            deployment.require(not output.exists(), 'both fresh and inherited rehearsal exist')
            results[partition] = dict(inherited['partitions'][partition], inherited_from=str(source),
                inherited_acceptance_sha256=deployment.digest(source / 'private-install-acceptance.json'))
            continue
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
