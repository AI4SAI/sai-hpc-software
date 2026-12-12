"""Six-atom SOC check using the pinned upstream oracle and a one-rank LAMMPS run."""
import csv
import json
import math
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

from source_cache import checksum

FIELDS = ('total_energy', 'atomic_energy', 'forces', 'spin_forces', 'spin_forces_vert', 'virial')
VARIANTS = ('baseline', 'rotated')


def compare(observed, expected):
    import numpy as np
    errors = {}
    for name in FIELDS:
        actual, reference = observed[name], expected[name]
        if actual.shape != reference.shape or not reference.size:
            raise ValueError(f'inconsistent {name} shape')
        error = float(np.max(np.abs(actual - reference)))
        if not math.isfinite(error) or error >= 1e-10:
            raise ValueError(f'FP64 mismatch for {name}: {error}')
        errors[name] = error
    return errors


def fixture(src, info, out):
    """Requires upstream training extras only while exporting the untrained model."""
    import numpy as np
    runpy.run_path(str(src / '_spingnn_source.py'))['activate_source_tree'](src)
    sys.path.insert(0, str(src / 'tests_native'))
    from test_contract_oracle import CASES, _config, _model, _eager
    from test_lammps_pair import POS, SPIN, TYPES, _cutoff
    from nequip.utils._global_options import global_options_context
    from spingnn2.export import export_model
    from spingnn2.reference import ReferenceModel

    case = next(c for c in CASES if c.name == 'soc-u2')
    config = _config(case, 'float64')
    with global_options_context(config):
        model = _model(case, config)
        manifest, _ = export_model(model, out / 'model', source_root=src)
        oracle = ReferenceModel.load(manifest)
        delta = POS[None, :, :] - POS[:, None, :]
        shifts = -np.rint(delta / 16)
        distances = np.linalg.norm(delta + 16 * shifts, axis=-1)
        i, j = np.nonzero((distances < _cutoff(oracle)) & (distances > 0))
        graph = dict(pos=POS.astype('float64'), atom_types=TYPES.astype('int64'), edge_index=np.array([i, j]),
                     cell=(np.eye(3) * 16)[None], pbc=np.ones((1, 3), dtype=bool),
                     edge_cell_shift=shifts[i, j], batch=np.zeros(len(POS), dtype='int64'))
        energies = []
        for index, name in enumerate(VARIANTS):
            graph['spin'] = np.roll(SPIN.astype('float64'), index, axis=1)
            reference = oracle.evaluate(graph)
            compare(reference, _eager(model, graph))
            energies.append(float(reference['total_energy'].item()))
            np.savez(out / f'graph-{name}.npz', **graph)
            np.savez(out / f'reference-{name}.npz', **{k: reference[k] for k in FIELDS})
    if abs(energies[1] - energies[0]) <= 1e-8:
        raise ValueError('missing spin response')
    data = dict(source_commit=info['source_commit'], seed=1793, trained_potential=False,
                hashes={p.name: checksum(p) for p in out.iterdir() if p.is_file()})
    (out / 'fixture.json').write_text(json.dumps(data, sort_keys=True) + '\n')


def lammps_input(graph, model, artifact):
    if graph['pos'].shape != (6, 3) or graph['spin'].shape != (6, 3) or graph['atom_types'].shape != (6,):
        raise ValueError('expected six atoms and spins')
    lines = ['units metal', 'atom_style spin', 'atom_modify map array', 'boundary p p p', 'newton on',
             'region box block 0 16 0 16 0 16 units box', 'create_box 2 box']
    for i, (pos, spin, typ) in enumerate(zip(graph['pos'], graph['spin'], graph['atom_types']), 1):
        lines.append(f'create_atoms {typ + 1} single ' + ' '.join(map(str, pos)) + ' units box')
        lines.append(f'set atom {i} spin/atom 1 ' + ' '.join(map(str, spin)))
    return '\n'.join([*lines, 'mass 1 55', 'mass 2 81',
                      'pair_style spingnn2 precision float64 math ieee profile yes',
                      f'pair_coeff * * "{model}" "{artifact}" 0 1', 'neighbor 0.7 bin',
                      'neigh_modify every 1 delay 0 check yes', 'compute sf all property/atom fmx fmy fmz',
                      'thermo_style custom step pe', 'thermo 1', 'thermo_modify norm no format float %.17g',
                      'dump snapshot all custom 1 result.dump id fx fy fz c_sf[*]',
                      'dump_modify snapshot sort id format float %.17g', 'run 0', ''])


def lammps_errors(log, dump, expected):
    import numpy as np
    matches = re.findall(r'^\s*0\s+([-+0-9.eE]+)\s*$', log, re.M)
    values = np.loadtxt(dump, skiprows=9)
    if len(matches) != 1 or values.shape != (6, 7) or not np.array_equal(values[:, 0], np.arange(1, 7)):
        raise ValueError('expected one energy and six ordered atom records')
    energy = float(matches[0])
    forces = values[:, 1:4]
    spin = values[:, 4:7] * (4.135667403e-3 / (2 * np.pi))
    errors = dict(energy=abs(energy - float(expected['total_energy'].item())),
                  forces=float(np.max(np.abs(forces - expected['forces']))),
                  spin_forces=float(np.max(np.abs(spin - expected['spin_forces']))))
    if not all(math.isfinite(e) and e <= 1e-11 for e in errors.values()):
        raise ValueError(f'LAMMPS mismatch: {errors}')
    if np.max(np.abs(forces)) <= 1e-8 or np.max(np.abs(spin)) <= 1e-8:
        raise ValueError('trivial force or spin force')
    return energy, errors


def check(prefix, info, case, out):
    """Run from an isolated Python interpreter. Do not import the training stack."""
    import numpy as np
    sys.path.insert(0, str(prefix / 'python'))
    import spingnn2
    from spingnn2.jit import prepare_jit_artifact
    from spingnn2.native import NativeModel
    from spingnn2.reference import ReferenceModel

    if not Path(spingnn2.__file__).resolve().is_relative_to(prefix / 'python'):
        raise ValueError('unexpected SpinGNN2 Python package')
    recorded = json.loads((case / 'fixture.json').read_text())
    files = {'model.sp2.json', 'model.sp2.bin'}
    files.update(f'{kind}-{name}.npz' for kind in ('graph', 'reference') for name in VARIANTS)
    if (recorded['source_commit'] != info['source_commit'] or recorded['trained_potential'] is not False
            or recorded['seed'] != 1793 or not files <= recorded['hashes'].keys()
            or any(recorded['hashes'][f] != checksum(case / f) for f in files)):
        raise ValueError('fixture does not match the candidate')
    backend = info['backend']
    gpu = backend == 'cuda'
    library = prefix / 'lib/libspingnn2.so.1'
    model = case / 'model.sp2.json'
    options = {'gpu_arch': 'sm_' + info['target'][2:]} if gpu else {'cxx': os.environ.get('CXX', 'g++')}
    artifact = prepare_jit_artifact(model, backend=backend, precision='float64', library=library,
                                    cache_dir=out / 'jit', **options)
    if gpu:
        cubin = artifact.parent / json.loads(artifact.read_text())['artifact']
        listing = subprocess.check_output(['cuobjdump', '--list-elf', cubin], text=True)
        if options['gpu_arch'] not in listing:
            raise ValueError('JIT cubin architecture mismatch')
    rows = []
    for name in VARIANTS:
        work = out / name
        work.mkdir()
        graph = dict(np.load(case / f'graph-{name}.npz'))
        expected = dict(np.load(case / f'reference-{name}.npz'))
        oracle = compare(ReferenceModel.load(model).evaluate(graph), expected)
        with NativeModel.load(model, backend=backend, precision='float64', artifact=artifact,
                              execution_mode='direct', library=library) as native:
            if native.backend != backend:
                raise ValueError('unexpected native backend')
            errors = compare(native.evaluate(graph), expected)
        (work / 'in.spin').write_text(lammps_input(graph, model, artifact))
        command = ['mpirun', '-np', '1', str(prefix / 'bin/lmp'), '-in', 'in.spin']
        if gpu:
            command += ['-k', 'on', 'g', '1', '-sf', 'kk', '-pk', 'kokkos', 'gpu/aware', 'off', 'neigh', 'half']
        with (work / 'stdout.log').open('w') as log:
            subprocess.run(command, cwd=work, check=True, stdout=log, stderr=subprocess.STDOUT)
        log = (work / 'stdout.log').read_text()
        if gpu and ('spingnn2/kk' not in log or not re.search(r'KOKKOS mode\b.*\bis enabled', log)
                    or not re.search(r'will use up to\s+1\s+GPU', log)):
            raise ValueError('missing single-GPU Kokkos pair style')
        energy, lmp = lammps_errors(log, work / 'result.dump', expected)
        rows.append(dict(variant=name, energy=energy, native=errors, oracle=oracle, lammps=lmp))
    if 'torch' in sys.modules:
        raise ValueError('unexpected training dependency')
    validate(rows)
    (out / 'science.json').write_text(json.dumps(rows, allow_nan=False) + '\n')


def validate(rows):
    if [row['variant'] for row in rows] != list(VARIANTS):
        raise ValueError('expected baseline and rotated results')
    for row in rows:
        for key in ('native', 'oracle', 'lammps'):
            fields = {'energy', 'forces', 'spin_forces'} if key == 'lammps' else set(FIELDS)
            if set(row[key]) != fields:
                raise ValueError(f'incomplete {key} result')
            for value in row[key].values():
                if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                        or (value > 1e-11 if key == 'lammps' else value >= 1e-10)):
                    raise ValueError(f'{key} error outside FP64 bounds')
    response = rows[1]['energy'] - rows[0]['energy']
    if not math.isfinite(response) or abs(response) <= 1e-8:
        raise ValueError('missing spin response')


def verify_trace(report):
    rows = csv.reader(report.splitlines())
    if not any(len(row) >= 8 and 'sp2_' in row[-1] and row[2].isdigit() and int(row[2]) > 0 for row in rows):
        raise ValueError('missing executed SpinGNN2 kernels')


if __name__ == '__main__':
    prefix, case, out = map(Path, sys.argv[1:])
    check(prefix, json.loads((prefix / 'share/spingnn.json').read_text()), case, out)
