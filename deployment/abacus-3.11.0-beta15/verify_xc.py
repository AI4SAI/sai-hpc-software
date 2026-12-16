#!/usr/bin/env python3
"""Same-binary XC comparisons inside an immutable candidate SIF allocation."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess


def call(argv, **kw):
    return subprocess.run([str(x) for x in argv], check=True, text=True, **kw)


def hash_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def result(path):
    log = (path / 'abacus.log').read_text()
    running = list(path.glob('OUT.*/running_scf.log'))
    if len(running) != 1:
        raise ValueError('missing final SCF output: ' + str(path))
    text = running[0].read_text()
    energies = re.findall(r'FINAL_ETOT_IS\s+([-+0-9.eE]+)', text)
    if not energies or not re.search(r'#SCF IS CONVERGED#', text):
        raise ValueError('SCF did not converge: ' + str(path))
    force_blocks = re.findall(r'TOTAL-FORCE\s*\(eV/Angstrom\)(.*?)(?:\n\s*\n|\Z)', text, re.S)
    forces = []
    for block in force_blocks:
        rows = re.findall(r'^\s*[A-Za-z][A-Za-z0-9]*\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*$', block, re.M)
        if rows:
            forces = [float(x) for row in rows for x in row]
    audit = re.findall(r'LIBXC_AUDIT host_calls=(\d+) device_calls=(\d+) device_points=(\d+) library=(\S+)', log)
    stress_blocks = re.findall(r'TOTAL-STRESS\s*\(kbar\)(.*?)(?:TOTAL-PRESSURE|\Z)', text, re.S)
    stress = []
    for block in stress_blocks:
        rows = re.findall(r'^\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*$', block, re.M)
        if len(rows) == 3:
            stress = [float(x) for row in rows for x in row]
    if not audit or not forces or len(stress) != 9:
        raise ValueError('missing XC trace or force/stress table: ' + str(path))
    records = [dict(host_calls=int(h), device_calls=int(d), device_points=int(p), library=lib)
               for h, d, p, lib in audit]
    values = [float(energies[-1]), *forces, *stress]
    if not all(math.isfinite(x) for x in values):
        raise ValueError('non-finite scientific output')
    return dict(energy_ev=values[0], forces_ev_angstrom=forces, stress_kbar=stress, audit=records,
                stdout_sha256=hash_file(path / 'abacus.log'), running_sha256=hash_file(running[0]))


def validate_selection(identity):
    """Accept explicit new builds or the exact frozen historical qualification."""
    if (identity.get('software') != 'abacus' or identity.get('source_sha') !=
            'e592db8e9651bd2eb69a571c3cc9728418f03267' or
            identity.get('partition') not in ('4V100', '16V100', '8V100V0')):
        raise ValueError('XC qualification requires the pinned beta15 GPU deployment')
    selected = identity.get('deployment')
    historical = (selected is None and identity.get('recipe_sha256') ==
                  '0c1edb01046cc5ff9c87644db50f7f742b315d2dc2dd06dee64e34b34c113b60')
    if selected != 'abacus-beta15-libxc721' and not historical:
        raise ValueError('XC qualification requires an explicit Libxc deployment selection')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('artifact', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.artifact.with_suffix('.json').read_text())
    identity = manifest['identity']
    validate_selection(identity)
    partition = os.environ['SLURM_JOB_PARTITION']
    if partition != identity['partition'] or identity['target'] == 'dsprhbm':
        raise ValueError('XC host/device qualification requires the matching GPU allocation')
    if hash_file(args.artifact) != manifest['sha256'] or not manifest['build_verified']:
        raise ValueError('candidate build identity is not verified')
    root = Path('/opt/devtools/libxc/7.2.1') / partition / 'cuda-gnu13'
    prefix = identity['install_prefix']
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    (output / 'tmp').mkdir()
    recipe = Path(__file__).resolve().parent
    call(['/opt/devtools/gcc/13.3.0/bin/gcc', '-shared', '-fPIC', '-O2',
          '-I' + str(root / 'include'), '-I/opt/devtools/nvidia/cuda-12.9.1/include',
          recipe / 'xc_audit.c', '-L/opt/devtools/nvidia/cuda-12.9.1/lib64',
          '-Wl,-rpath,/opt/devtools/nvidia/cuda-12.9.1/lib64', '-lcudart', '-ldl',
          '-o', output / 'xc_audit.so'])
    base = ['apptainer', 'exec', '--cleanenv', '--no-home', '--nv',
            '--no-mount', 'bind-paths,home,cwd,tmp,hostfs']
    for directory in ('/usr', '/lib', '/lib64', '/opt/devtools'):
        base += ['--bind', directory + ':' + directory + ':ro']
    base += ['--bind', str(output) + ':/qualification:rw', '--bind', str(output / 'tmp') + ':/tmp:rw',
             '--env', 'TMPDIR=/tmp', '--env', 'OMP_NUM_THREADS=1',
             '--env', 'CUDA_VISIBLE_DEVICES=' + os.environ.get('CUDA_VISIBLE_DEVICES', '0')]
    call(base + ['--pwd', '/', args.artifact, '/usr/bin/cp', '-a', prefix + '/share/sai/benchmark-cases', '/qualification/fixtures'])
    evidence = dict(identity=identity, image_sha256=manifest['sha256'], job=os.environ['SLURM_JOB_ID'],
                    libxc_sha256=hash_file(root / 'lib/libxc.so'), cases={})
    for name, source, functional in [('pbe', 'pw', 'GGA_X_PBE+GGA_C_PBE'),
                                      ('lda', 'pw', 'LDA_X+LDA_C_PZ'), ('hse', 'hse', 'HSE')]:
        pair = {}
        for backend in ('cpu', 'gpu'):
            directory = output / (name + '-' + backend)
            shutil.copytree(output / 'fixtures' / source, directory)
            lines = (directory / 'INPUT').read_text().splitlines()
            replaced = {'device', 'device_xc', 'dft_functional', 'kpar', 'bndpar', 'cal_force', 'cal_stress', 'scf_thr'}
            lines = [line for line in lines if not line.split() or line.split()[0].lower() not in replaced]
            lines += ['device gpu', 'device_xc ' + backend, 'dft_functional ' + functional,
                      'kpar 1', 'bndpar 1', 'cal_force 1', 'cal_stress 1', 'scf_thr 1e-9']
            (directory / 'INPUT').write_text('\n'.join(lines) + '\n')
            script = ('source "$1/share/sai/runtime-env.sh"; '
                      'export LD_PRELOAD=/qualification/xc_audit.so; exec "$1/bin/abacus"')
            with (directory / 'abacus.log').open('w') as log:
                call(base + ['--pwd', '/qualification/' + directory.name, args.artifact,
                             '/usr/bin/bash', '-ec', script, 'bash', prefix], stdout=log, stderr=subprocess.STDOUT,
                     timeout=900)
            pair[backend] = result(directory)
            calls = sum(row['device_calls'] for row in pair[backend]['audit'])
            hosts = sum(row['host_calls'] for row in pair[backend]['audit'])
            if (backend == 'cpu' and (calls or not hosts)) or (backend == 'gpu' and not calls):
                raise ValueError('requested XC path was not executed: ' + directory.name)
            if any(not row['library'].startswith(str(root) + '/lib/') for row in pair[backend]['audit']):
                raise ValueError('unexpected Libxc runtime library')
        cpu, gpu = pair['cpu'], pair['gpu']
        if len(cpu['forces_ev_angstrom']) != len(gpu['forces_ev_angstrom']):
            raise ValueError('force dimensions differ')
        energy_error = abs(cpu['energy_ev'] - gpu['energy_ev'])
        force_error = max(abs(a-b) for a, b in zip(cpu['forces_ev_angstrom'], gpu['forces_ev_angstrom']))
        stress_error = max(abs(a-b) for a, b in zip(cpu['stress_kbar'], gpu['stress_kbar']))
        evidence['cases'][name] = dict(results=pair, energy_error_ev=energy_error,
                                        force_error_ev_angstrom=force_error, stress_error_kbar=stress_error)
        (output / 'evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
        if energy_error > 1e-5 or force_error > 1e-5 or stress_error > 1e-4:
            raise ValueError('XC host/device numerical mismatch: ' + name)
    evidence['verified'] = True
    (output / 'evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
    (output / 'PASS').write_text('CPU/GPU XC energy and force comparison; actual device-pointer calls.\n')


if __name__ == '__main__':
    main()
