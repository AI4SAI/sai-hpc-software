#!/usr/bin/env python3
"""Exercise installed force-field data, CPU/Reference/CUDA forces and CUDA MD."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import openmm as mm
from openmm import app, unit


def main():
    if not __debug__:
        raise ValueError('scientific acceptance requires Python assertions')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--installation-log', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    log = args.installation_log.read_text()
    if ('All differences are within tolerance.' not in log or 'Error computing forces' in log
            or not all(name + ' - Successfully computed forces' in log for name in ('Reference', 'CPU', 'CUDA'))):
        raise ValueError('testInstallation did not verify all platforms')
    prefix = args.prefix.resolve()
    assert Path(mm.__file__).resolve().is_relative_to(prefix / 'python')
    assert mm.Platform.getOpenMMVersion() == '8.6.1'
    assert mm.version.git_revision == 'b399af4725573963b46d6c1083fdcf7a37615857'
    assert mm.Platform.getPluginLoadFailures() == (), mm.Platform.getPluginLoadFailures()
    platforms = [mm.Platform.getPlatform(i).getName() for i in range(mm.Platform.getNumPlatforms())]
    assert set(platforms) == {'Reference', 'CPU', 'CUDA'}, platforms
    field = app.ForceField('amber14/tip3pfb.xml')
    model = app.Modeller(app.Topology(), [])
    model.addSolvent(field, boxSize=mm.Vec3(2, 2, 2) * unit.nanometer)
    system = field.createSystem(model.topology, nonbondedMethod=app.PME,
                               nonbondedCutoff=0.8 * unit.nanometer,
                               constraints=app.HBonds, rigidWater=True, ewaldErrorTolerance=5e-5)
    energy_unit = unit.kilojoule_per_mole
    force_unit = energy_unit / unit.nanometer
    results, reference = {}, None
    for name, precision in [('Reference', None), ('CPU', None), ('CUDA', 'mixed'), ('CUDA', 'double')]:
        integrator = mm.VerletIntegrator(0.001 * unit.picosecond)
        platform = mm.Platform.getPlatformByName(name)
        props = {'Precision': precision, 'DeviceIndex': '0', 'DeterministicForces': 'true'} if precision else {}
        if name == 'CPU':
            props['Threads'] = '2'
        context = mm.Context(system, integrator, platform, props)
        context.setPositions(model.positions)
        state = context.getState(getEnergy=True, getForces=True)
        energy = state.getPotentialEnergy().value_in_unit(energy_unit)
        force = state.getForces(asNumpy=True).value_in_unit(force_unit)
        assert np.isfinite(energy) and np.all(np.isfinite(force))
        key = name + ('-' + precision if precision else '')
        properties = {p: platform.getPropertyValue(context, p) for p in platform.getPropertyNames()}
        row = dict(energy_kj_mol=energy, force_rms_kj_mol_nm=float(np.sqrt(np.mean(force**2))), properties=properties)
        if reference is None:
            reference = energy, force
        else:
            delta = force - reference[1]
            median = float(np.median(np.linalg.norm(delta, axis=1) / np.maximum(np.linalg.norm(reference[1], axis=1), 1e-12)))
            rms = float(np.linalg.norm(delta) / np.linalg.norm(reference[1]))
            per_atom = abs(energy - reference[0]) / system.getNumParticles()
            row.update(median_relative_force=median, relative_force_rms=rms, energy_error_per_atom_kj_mol=per_atom)
            # Same median 1e-4 criterion as upstream testInstallation, plus RMS
            # and per-atom energy gates for this PME Ewald tolerance of 5e-5.
            assert median < 1e-4 and rms < 2e-4 and per_atom < 1e-4, row
        if precision == 'mixed':
            assert 'V100' in properties['DeviceName'] and properties['Precision'] == 'mixed'
            mm.LocalEnergyMinimizer.minimize(context, 10, 100)
            context.setVelocitiesToTemperature(100 * unit.kelvin, 20261210)
            context.applyVelocityConstraints(1e-8)
            initial = context.getState(getEnergy=True, getPositions=True)
            total0 = (initial.getPotentialEnergy() + initial.getKineticEnergy()).value_in_unit(energy_unit)
            positions0 = initial.getPositions(asNumpy=True).value_in_unit(unit.nanometer)
            integrator.step(100)
            final = context.getState(getEnergy=True, getPositions=True)
            total1 = (final.getPotentialEnergy() + final.getKineticEnergy()).value_in_unit(energy_unit)
            displacement = float(np.linalg.norm(final.getPositions(asNumpy=True).value_in_unit(unit.nanometer) - positions0))
            drift = abs(total1 - total0) / max(abs(total0), 1)
            assert np.isfinite(total1) and displacement > 1e-6 and drift < 0.005
            row['md'] = dict(steps=100, timestep_ps=0.001, initial_total_kj_mol=total0,
                             final_total_kj_mol=total1, relative_energy_drift=drift,
                             displacement_norm_nm=displacement)
            row['gpu_processes'] = subprocess.check_output(
                ['nvidia-smi', '--query-compute-apps=pid,gpu_uuid,used_memory', '--format=csv'], text=True)
            row['loaded_gpu_libraries'] = sorted({line.split()[-1] for line in Path('/proc/self/maps').read_text().splitlines()
                                                 if any(s in line for s in ('libcuda', 'libnvrtc', 'libcufft', 'libOpenMM'))})
        results[key] = row
        del context, integrator
    # Every delivered ELF must resolve using only its installation and site libs.
    linked = {}
    for path in prefix.rglob('*.so*'):
        if not path.is_file():
            continue
        with path.open('rb') as stream:
            is_elf = stream.read(4) == b'\x7fELF'
        if is_elf:
            output = subprocess.check_output(['/usr/bin/ldd', str(path)], text=True)
            assert 'not found' not in output and '/workspace/' not in output and '/home/' not in output, output
            linked[str(path.relative_to(prefix))] = output
    record = dict(accepted=True, version=mm.Platform.getOpenMMVersion(), source=mm.version.git_revision,
                  prefix=str(prefix), python=sys.executable, python_version=sys.version,
                  numpy=np.__version__, job=os.environ.get('SLURM_JOB_ID', os.environ.get('SAI_BUILD_JOB')),
                  node=os.environ.get('SAI_BUILD_NODE', os.uname().nodename),
                  platforms=platforms, particles=system.getNumParticles(), results=results,
                  linked_libraries=linked, import_path=mm.__file__,
                  data_path=str(Path(app.__file__).parent / 'data'),
                  gpu=subprocess.check_output(['nvidia-smi', '--query-gpu=name,uuid,driver_version', '--format=csv'], text=True),
                  thresholds=dict(median_relative_force=1e-4, force_relative_rms=2e-4,
                                  energy_per_atom_kj_mol=1e-4, md_relative_energy_drift=0.005))
    args.output.write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps(dict(accepted=True, particles=record['particles'], results=results), indent=2))


if __name__ == '__main__':
    main()
