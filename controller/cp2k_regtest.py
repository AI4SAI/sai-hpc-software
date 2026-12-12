#!/usr/bin/env python3
"""Prepare nine upstream CP2K cases or verify an externally executed suite.

Both commands read a local CP2K Git repository at a full commit ID.
Prepare creates TASK/tests for do_regtest.py and the adaptation diff.
Use an authorized external runner with TASK/results/regtesting as workbasedir.
Verify expects the original tester layout under TASK/results with version.txt,
harness-exit-code, regtest.log, devices.json, and a single TEST-*/QS tree.
Each executed input needs its .out and rank-<input>-<rank>.json traces with
rank, size, omp_threads, cores (socket/core pairs), gpu, binary and image_sha256.
No jobs are submitted and no publication state is changed.
"""
import argparse
import ast
import difflib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from cp2k_feature_contract import check_flags
from source_cache import sha

# Keep backend-specific ELPA variants out; retain the two generic block sizes.
# None marks control cases outside the six mandatory dispatch checks.
CASES = {
    'regtest-cusolver': {'H2O-6.inp': None,
        'Si8-generalized.inp': 'cp_fm_general_cusolver',
        'Si8-generalized-complex.inp': 'cp_cfm_general_cusolver'},
    'regtest-elpa': {'cplx_kp.inp': None,
        'tailblock_hang.inp': 'cp_fm_diag_cusolver',
        'H13-tailblock.inp': 'cp_fm_diag_cusolver'},
    'regtest-elpa-2': {'H2O-elpa-redistribute.inp': None},
    'regtest-elpa-qr': {'si128-elpa.inp': 'cp_fm_diag_cusolver',
        'si128-elpa-qr.inp': 'cp_fm_diag_cusolver'},
}
HARNESS = ('do_regtest.py', 'SLOW_TESTS_SUPPRESSIONS', 'HUGE_TESTS_SUPPRESSIONS')
MATCHERS = {'E_total': ('Total energy:', 3),
            'M011': ('ENERGY| Total FORCE_EVAL', 9), 'M095': ('Fermi energy:', 3)}
TIMER = re.compile(r'^\s*(cp_(?:fm_diag|fm_general|cfm_general)_cusolver)\s+(\d+)\s+', re.M)


def specs(text):
    result = tomllib.loads(text)
    for checks in result.values():
        for check in checks:
            if (set(check) != {'matcher', 'tol', 'ref'} or check['matcher'] not in MATCHERS or
                    any(isinstance(check[k], bool) or not isinstance(check[k], (int, float)) or
                        not math.isfinite(check[k]) for k in ('ref', 'tol')) or check['tol'] < 0):
                raise ValueError('upstream matcher changed; review the tester coverage')
    return result


def harness_sources(read_source):
    """Follow the frozen harness's local imports and sibling data, without running it.

    Older revisions import matchers.py; newer ones load matchers.toml and import
    matcher_classes.py directly. Follow transitive helpers as well. The tester's
    Python 3.11+ runtime supplies tomllib and typing, so the upstream compatibility
    fallbacks do not require pip, toml or typing_extensions installations.
    """
    pending, files = list(HARNESS), {}
    while pending:
        name = pending.pop(0)
        if name in files:
            continue
        data = read_source('tests/' + name)  # Missing dependencies must fail setup.
        files[name] = data
        if not name.endswith('.py'):
            continue
        for node in ast.walk(ast.parse(data, filename=name)):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    raise ValueError('unsupported relative harness import in ' + name)
                modules = [node.module]
            for module in modules:
                if module.split('.')[0] in sys.stdlib_module_names | {'pip', 'toml', 'typing_extensions'}:
                    continue
                if not re.fullmatch(r'[A-Za-z_]\w*', module):
                    raise ValueError('unsupported harness package import: ' + module)
                pending.append(module + '.py')
            # Upstream loads its matcher table via Path(__file__).with_name(...).
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'with_name' and len(node.args) == 1
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                sibling = node.args[0].value
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', sibling):
                    raise ValueError('unsupported harness sibling data: ' + sibling)
                pending.append(sibling)
    return files


def prepare(read_source):
    """Collect all files before writing a new suite directory."""
    files, differences = {}, []

    def upstream(relative):
        data = read_source('tests/' + relative)
        files['upstream/tests/' + relative] = data
        return data

    for name, data in harness_sources(read_source).items():
        files['upstream/tests/' + name] = data
        files['tests/' + name] = data
    files['tests/QS/sample_xyz/SI_8.xyz'] = upstream('QS/sample_xyz/SI_8.xyz')
    files['tests/TEST_DIRS'] = ''.join(f'QS/{d} cusolvermp\n' for d in CASES).encode()
    native = read_source('tests/QS/regtest-cusolver/Si8-generalized.inp')
    minimum = re.search(rb'^[ \t]*CUSOLVER_N_MIN[ \t]+([1-9]\d*)[ \t]*$', native, re.M | re.I)
    for directory, inputs in CASES.items():
        original_specs = specs(upstream(f'QS/{directory}/TEST_FILES.toml').decode())
        selected_specs = []
        for name, timer in inputs.items():
            relative = f'QS/{directory}/{name}'
            before = upstream(relative).decode()
            after = before
            if directory != 'regtest-cusolver':
                solver = 'PREFERRED_DIAG_LIBRARY CUSOLVER'
                if minimum and timer == 'cp_fm_diag_cusolver':
                    solver += f'\n  CUSOLVER_N_MIN {minimum[1].decode()}\n  DIRECT_GENERALIZED_DIAGONALIZATION F'
                after = re.sub(r'^[ \t]*ELPA_\w+[^\n]*\n', '', after, flags=re.M | re.I)
                after, count = re.subn(r'^([ \t]*)PREFERRED_DIAG_LIBRARY[ \t]+ELPA\b',
                                       r'\1' + solver, after, flags=re.M | re.I)
                if count == 0 and name == 'tailblock_hang.inp' and after.count('&GLOBAL\n') == 1:
                    after = after.replace('&GLOBAL\n', '&GLOBAL\n  ' + solver + '\n', 1)
                elif count != 1:
                    raise ValueError('upstream solver selection changed: ' + relative)
            files['tests/' + relative] = after.encode()
            differences += difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                fromfile='upstream/tests/' + relative, tofile='tests/' + relative)
            if not original_specs[name] and name != 'tailblock_hang.inp':
                raise ValueError('missing upstream numerical check: ' + name)
            checks = ['{matcher=' + json.dumps(c['matcher']) + ', tol=' + repr(c['tol']) +
                      ', ref=' + repr(c['ref']) + '}' for c in original_specs[name]]
            selected_specs.append(json.dumps(name) + ' = [' + ', '.join(checks) + ']\n')
        text = ''.join(selected_specs)
        if specs(text) != {name: original_specs[name] for name in inputs}:
            raise ValueError('matcher/reference/tolerance changed')
        files[f'tests/QS/{directory}/TEST_FILES.toml'] = text.encode()
    files['adaptations.diff'] = ''.join(differences).encode()
    return files


def numeric_result(output, check):
    pattern, column = MATCHERS[check['matcher']]
    rows = [line for line in output.splitlines() if pattern in line]
    if not rows:
        raise ValueError('missing numerical result: ' + check['matcher'])
    value = float(rows[-1].split()[column - 1].replace('D', 'E'))
    error = abs((value - check['ref']) / check['ref'] if check['ref'] else value)
    if not math.isfinite(value) or error > check['tol']:
        raise ValueError(f'{check["matcher"]}: difference {error} exceeds {check["tol"]}')
    return dict(check, value=value, relative_error=error)


def verify(task, files, revision, binary, image_sha256):
    """Revalidate prepared files, numerical outputs and per-rank records."""
    def read(relative):
        path = task / relative
        if path.resolve() != path or not path.is_file():
            raise ValueError('missing or redirected suite file: ' + str(relative))
        return path.read_bytes()

    for relative, expected in files.items():
        if read(relative) != expected:
            raise ValueError('regression inputs or harness changed: ' + relative)
    flags = check_flags(read('results/version.txt').decode(), 'gpu')
    missing = {'libxc_gpu', 'libwignernj', 's_dftd3', 'openblas'} - set(flags)
    if missing:
        raise ValueError('development CP2K feature loss: ' + ', '.join(sorted(missing)))
    if read('results/harness-exit-code').strip() != b'0':
        raise ValueError('upstream regression harness failed')
    report = read('results/regtest.log').decode()
    if re.findall(r'^Status: (\S+)$', report, re.M) != ['OK']:
        raise ValueError('upstream regression status is not OK')
    workdirs = list((task / 'results/regtesting').glob('TEST-*'))
    if len(workdirs) != 1:
        raise ValueError('expected exactly one upstream regression run')
    devices = json.loads(read('results/devices.json'))
    if (not isinstance(devices, list) or len(devices) != 4 or
            not all(isinstance(device, str) and device for device in devices) or len(set(devices)) != 4):
        raise ValueError('expected four distinct allocated GPUs')
    results, checks = [], 0
    for directory, inputs in CASES.items():
        definitions = specs(files[f'tests/QS/{directory}/TEST_FILES.toml'].decode())
        folder = workdirs[0].relative_to(task) / 'QS' / directory
        for name, timer in inputs.items():
            if read(folder / name) != files[f'tests/QS/{directory}/{name}']:
                raise ValueError('executed input differs from its prepared case: ' + name)
            output = read(folder / (name + '.out')).decode()
            if 'PROGRAM ENDED AT' not in output or re.search(r'\bABORT\b', output):
                raise ValueError('CP2K did not finish: ' + name)
            revisions = re.findall(r'CP2K\| source code revision number:\s*(\S+)', output)
            if len(revisions) != 1 or len(revisions[0]) < 7 or not revision.startswith(revisions[0]):
                raise ValueError('executed CP2K source differs from candidate')
            timers = {key: int(count) for key, count in TIMER.findall(output) if int(count)}
            if timer and set(timers) != {timer}:
                raise ValueError('cuSOLVERMp dispatch differs: ' + name)
            numerical = [numeric_result(output, check) for check in definitions[name]]
            checks += max(1, len(numerical))
            used, assigned = set(), []
            for rank in range(4):
                trace = json.loads(read(folder / f'rank-{name}-{rank}.json'))
                cores = {tuple(c) for c in trace['cores']}
                if (trace['rank'] != rank or trace['size'] != 4 or trace['omp_threads'] != 4 or
                        trace['binary'] != binary or trace['image_sha256'] != image_sha256 or
                        any(len(c) != 2 or any(type(i) is not int or i < 0 for i in c) for c in cores) or
                        len(cores) != 4 or cores & used):
                    raise ValueError('incorrect rank placement or candidate identity')
                used |= cores
                assigned.append(trace['gpu'])
            if set(assigned) != set(devices):
                raise ValueError('ranks did not use the four allocated GPUs')
            results.append(dict(input=f'QS/{directory}/{name}', matchers=numerical, timers=timers,
                                coverage=timer or 'control', physical_cores=len(used)))
    for kind, expected in (('FAILED', 0), ('WRONG', 0), ('CORRECT', checks)):
        if re.findall(r'^Number of\s+' + kind + r'\s+tests\s+(\d+)$', report, re.M) != [str(expected)]:
            raise ValueError('regression report count differs from the verified cases')
    return dict(cases=results, reported_checks=checks, revision=revision, image_sha256=image_sha256,
                numerical_checks=sum(len(case['matchers']) for case in results))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='action', required=True)
    for action in ('prepare', 'verify'):
        command = commands.add_parser(action)
        command.add_argument('repository', type=Path, help='local CP2K Git checkout or bare repository')
        command.add_argument('revision', type=sha, help='full CP2K commit SHA')
        command.add_argument('task', type=Path, help='suite directory')
        if action == 'verify':
            command.add_argument('--binary', required=True, help='expected executable path inside the image')
            command.add_argument('--image-sha256', required=True, help='expected image SHA-256')
    args = parser.parse_args()

    git = ['git', '--no-replace-objects', '-c', 'protocol.allow=never', '-C',
           str(args.repository), 'cat-file']

    def read_source(name):
        return subprocess.check_output([*git, 'blob', args.revision + ':' + name])

    try:
        if subprocess.check_output([*git, '-t', args.revision]).strip() != b'commit':
            raise ValueError('expected a CP2K commit')
        task = args.task.resolve()
        files = prepare(read_source)
        if args.action == 'prepare':
            task.mkdir()
            for relative, content in files.items():
                path = task / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            result = dict(prepared=sum(map(len, CASES.values())), revision=args.revision)
        else:
            if not re.fullmatch('[0-9a-f]{64}', args.image_sha256) or not Path(args.binary).is_absolute():
                raise ValueError('expected a full image SHA-256 and an absolute executable path')
            result = verify(task, files, args.revision, args.binary, args.image_sha256)
        print(json.dumps(result, sort_keys=True))
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
