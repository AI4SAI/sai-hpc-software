#!/usr/bin/python3
"""Create a writable Lean project using the site's fixed, offline Mathlib cache."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    prefix = Path(__file__).resolve().parent.parent
    mathlib = prefix / 'share/mathlib'
    upstream = json.loads((mathlib / 'lake-manifest.json').read_text())
    directory = args.directory.absolute()
    directory.mkdir(parents=True, exist_ok=False)
    (directory / 'lean-toolchain').write_text('leanprover/lean4:v4.36.0\n')
    (directory / 'lakefile.toml').write_text(
        'name = "sai_proofs"\nversion = "0.1.0"\ndefaultTargets = ["Proofs"]\n\n'
        '[[require]]\nname = "mathlib"\npath = ' + json.dumps(str(mathlib)) + '\n\n'
        '[[lean_lib]]\nname = "Proofs"\n')
    dependencies = [dict(type='path', name='mathlib', scope='', inherited=False,
                        dir=str(mathlib), configFile='lakefile.lean', manifestFile='lake-manifest.json')]
    for package in upstream['packages']:
        dependencies.append(dict(type='path', name=package['name'], scope=package.get('scope', ''),
            inherited=True, dir=str(mathlib / '.lake/packages' / package['name']),
            configFile=package['configFile'], manifestFile=package['manifestFile']))
    manifest = dict(version='1.3.0', name='sai_proofs', lakeDir='.lake',
                    packagesDir='.lake/packages', fixedToolchain=True, packages=dependencies)
    (directory / 'lake-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    (directory / 'Proofs.lean').write_text(
        'module\nimport Mathlib\n\n'
        'theorem sai_square (x y : ℝ) : (x + y)^2 = x^2 + 2*x*y + y^2 := by ring\n'
        'theorem sai_positive (x : ℝ) (h : 3 < x) : 1 < x := by linarith\n'
        'example : (∑ i ∈ Finset.range 10, i) = 45 := by norm_num\n')
    print('Created ' + str(directory))
    print('Run lake build in this directory. Dependencies are pinned to the read-only site cache.')


if __name__ == '__main__':
    main()
