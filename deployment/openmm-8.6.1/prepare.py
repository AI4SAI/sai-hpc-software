#!/usr/bin/env python3
"""Assemble a new offline administrator package from three accepted SAI runs."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

from build import PACKAGE, PROJECT, REPO, TARGET_NAMES, TARGETS, checked_request, checksum, safe_name, write
from export_native import verify_export
from native_module import render_native_selector


def accounting(job, partition):
    fields = ['JobID', 'Partition', 'NodeList', 'State', 'ExitCode', 'Elapsed', 'AllocCPUS', 'AllocTRES']
    lines = subprocess.check_output(['sacct', '-X', '-j', job, '-nP',
                                     '--format=' + ','.join(fields)], text=True).strip().splitlines()
    if len(lines) != 1:
        raise ValueError('expected one Slurm accounting record')
    row = dict(zip(fields, lines[0].split('|')))
    if (row['JobID'] != job or row['Partition'] != partition
            or row['State'] != 'COMPLETED' or row['ExitCode'] != '0:0'):
        raise ValueError('wrong partition or unsuccessful Slurm job')
    return row


def collect(run):
    request = checked_request(run)
    identity = request['identity']
    proof = run / 'results'
    completed = json.loads((proof / 'completed.json').read_text())
    if (completed.get('accepted') is not True or completed['identity'] != identity
            or completed['routes'] != ['sif', 'extracted-layout', 'extracted-native']
            or completed['compile_job'] != (run / 'job.id').read_text().strip()):
        raise ValueError('incomplete or mismatched build acceptance')
    qualification = proof / 'ctest-qualification.json'
    tests = json.loads(qualification.read_text())
    charge = 'fixture_correction' in tests
    if (checksum(qualification) != completed['upstream_qualification_sha256']
            or tests.get('accepted') is not True or tests['unique_tests'] != 342
            or tests['attempts'][-1]['failures'] or (charge and identity['partition'] != '8V100V0')
            or completed['job'] != (run / ('charge.id' if charge else 'job.id')).read_text().strip()):
        raise ValueError('upstream qualification does not match the accepted job')
    partition = identity['partition']
    row = accounting(completed['job'], partition)
    prefix = identity['install_prefix']
    for stage in ['build', *completed['routes']]:
        result = json.loads((proof / (stage + '-science.json')).read_text())
        expected = str(run / 'extracted') if stage == 'extracted-native' else prefix
        if (result.get('accepted') is not True or result['source'] != identity['source_sha']
                or result['prefix'] != expected or result['job'] != completed['job']):
            raise ValueError('missing or mismatched scientific acceptance: ' + stage)
    image = run / ('openmm-8.6.1-' + partition + '.sif')
    if (str(image) != completed['image'] or image.is_symlink() or image.stat().st_mode & 0o222
            or checksum(image) != completed['image_sha256']):
        raise ValueError('accepted image changed')
    receipt = json.loads((run / 'extracted/share/sai/export.json').read_text())
    export = dict(schema=2, image_sha256=completed['image_sha256'], expected_install_prefixes=[prefix],
                  installations=[dict(path='.', **receipt)],
                  validation='integrity-checked; native science and performance acceptance still required')
    verify_export(run / 'extracted', export, completed['image_sha256'], [identity])
    return dict(identity=identity, image='images/' + image.name, image_sha256=completed['image_sha256'],
                frozen_recipe='frozen-recipes/' + identity['recipe_sha256'],
                compile_job=completed['compile_job'], accounting=row, export_receipt=export,
                acceptance='evidence/' + partition + '/completed.json',
                acceptance_sha256=checksum(proof / 'completed.json'))


def prepare(run_id, destination):
    safe_name(run_id)
    if destination.exists() or destination.resolve() != destination or destination.is_relative_to(REPO):
        raise ValueError('use a new, canonical absolute destination outside the checkout')
    runs = [PROJECT / 'runs' / (run_id + '-' + TARGETS[target]['partition']) for target in TARGET_NAMES]
    rows = [collect(run) for run in runs]
    selectors = {render_native_selector(row['identity']) for row in rows}
    if (len(selectors) != 1 or len({row['image_sha256'] for row in rows}) != 3
            or len({row['compile_job'] for row in rows}) != 3):
        raise ValueError('expected one common selector and three distinct native images')
    destination.mkdir(parents=True, mode=0o755)
    for name in ('images', 'evidence', 'tools'):
        (destination / name).mkdir(mode=0o755)
    for run, row in zip(runs, rows):
        image = destination / row['image']
        shutil.copyfile(run / image.name, image)
        if checksum(image) != row['image_sha256']:
            raise ValueError('copied image differs from the accepted one')
        proof = destination / row['acceptance']
        shutil.copytree(run / 'results', proof.parent)
        if checksum(proof) != row['acceptance_sha256']:
            raise ValueError('acceptance evidence changed while copying')
        shutil.copyfile(run / 'input/request.json', proof.parent / 'request.json')
        shutil.copyfile(run / 'extracted/share/sai/manifest.json', proof.parent / 'manifest.json')
    files = checked_request(runs[0])['recipe_files']
    frozen = destination / rows[0]['frozen_recipe']
    for name, expected in files.items():
        target = frozen / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, target)
        if checksum(target) != expected:
            raise ValueError('frozen recipe changed during assembly')
    write(frozen / 'files.json', files)
    for name in ('README.md', 'install.sh', 'install.py', 'accept-installed.py', 'module-verify.sh',
                 'accept.py', 'lock.json'):
        shutil.copyfile(PACKAGE / name, destination / name)
    for path in (frozen / 'controller').glob('*.py'):
        shutil.copyfile(path, destination / 'tools' / path.name)
    write(destination / 'release.json', dict(schema=1, software='openmm', version='8.6.1', deliveries=rows))
    (destination / '8.6.1-auto').write_text(selectors.pop())
    hashes = []
    for path in [destination, *sorted(destination.rglob('*'))]:
        if path.is_dir():
            path.chmod(0o755)
        else:
            path.chmod(0o444 if path.suffix == '.sif' else 0o644)
            hashes.append(checksum(path) + '  ' + path.relative_to(destination).as_posix())
    manifest = destination / 'SHA256SUMS'
    manifest.write_text('\n'.join(hashes) + '\n')
    manifest.chmod(0o644)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    prepare(args.run_id, args.destination)
    print(args.destination)
