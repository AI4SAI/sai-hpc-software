#!/usr/bin/env python3
"""Qualify the diagnosed unseeded charge-update fixture with a fixed seed.

Only the test fixture is rebuilt. Its assertions, tolerances and all installed
scientific libraries remain unchanged; the original header and binary are restored.
"""
import difflib
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import xml.etree.ElementTree as ET

TEST = 'TestCpuConstantPotentialForce'
HEADER_SHA = 'e023ff074ae8e0c9da0f5b395ed37bf88dfbe4e4a41ce2400ddfc3f5728ff274'
SIGNATURE = 'exception: Assertion failure at TestConstantPotentialForce.h:1107'
PROOF = Path('/results')
EVIDENCE = ('ctest.xml', 'charge-diagnostic/summary.json', 'charge-fixture.patch',
            'charge-fixture-build.log', 'ctest-charge-fixed.log', 'ctest-charge-fixed.xml')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def original_failure(proof):
    failures = [case for case in ET.parse(proof / 'ctest.xml').getroot().iter('testcase')
                if case.find('failure') is not None or case.find('error') is not None]
    return (len(failures) == 1 and failures[0].attrib['name'] == TEST
            and ''.join(failures[0].itertext()).strip() == SIGNATURE)


def validate(proof):
    record = json.loads((proof / 'charge-fixture-qualification.json').read_text())
    if not original_failure(proof) or record.get('accepted') is not True:
        raise ValueError('charge correction does not match the original failure')
    if (record['original_header_sha256'] != HEADER_SHA or record['seed'] != 20261210
            or record['exit_code'] != 0 or not record['installed_libraries_unchanged']
            or record['restored_header_sha256'] != HEADER_SHA
            or record['original_binary_sha256'] != record['restored_binary_sha256']):
        raise ValueError('invalid test-only charge correction')
    if set(record['evidence_sha256']) != set(EVIDENCE):
        raise ValueError('charge correction evidence changed or incomplete')
    for name, expected in record['evidence_sha256'].items():
        if digest(proof / name) != expected:
            raise ValueError('charge correction evidence changed')
    cases = list(ET.parse(proof / 'ctest-charge-fixed.xml').getroot().iter('testcase'))
    if (len(cases) != 1 or cases[0].attrib['name'] != TEST
            or any(cases[0].find(tag) is not None for tag in ('failure', 'error', 'skipped'))):
        raise ValueError('corrected charge fixture did not pass')
    return record


def main():
    request = json.loads(Path('/input/job/request.json').read_text())
    if (request['identity']['source_sha'] != 'b399af4725573963b46d6c1083fdcf7a37615857'
            or request['identity']['partition'] != '8V100V0' or not original_failure(PROOF)
            or digest('/workspace/source/tests/TestConstantPotentialForce.h') != HEADER_SHA):
        raise ValueError('not the diagnosed 8V100V0 test fixture')
    if (PROOF / 'charge-fixture-qualification.json').exists():
        raise ValueError('charge fixture qualification already attempted')
    runpy.run_path(str(Path(__file__).with_name('diagnose-charge.py')))
    summary = json.loads((PROOF / 'charge-diagnostic/summary.json').read_text())
    if (summary['original_header_sha256'] != HEADER_SHA or not summary['installed_libraries_unchanged']
            or summary['original_header_sha256'] != summary['restored_header_sha256']
            or summary['original_binary_sha256'] != summary['restored_binary_sha256']
            or len(summary['runs']) != 6 or any(row['exit_code'] for row in summary['runs'])
            or [row['seed'] for row in summary['runs']] != [None, None, None, 1, 2, 20261210]):
        raise ValueError('the bounded charge diagnostic has not passed')
    prefix = Path(request['identity']['install_prefix'])
    libraries = {str(path): digest(path) for path in prefix.rglob('*.so')}
    if not libraries or libraries != summary['installed_libraries']:
        raise ValueError('installed libraries changed since diagnosis')
    header = Path('/workspace/source/tests/TestConstantPotentialForce.h')
    original = header.read_bytes()
    if digest(header) != HEADER_SHA:
        raise ValueError('unexpected original test source')
    replacement = original.replace(b'testContext.setVelocitiesToTemperature(300);',
                                   b'testContext.setVelocitiesToTemperature(300, 20261210);')
    if original.count(b'testContext.setVelocitiesToTemperature(300);') != 1:
        raise ValueError('unexpected velocity fixture')
    patch = ''.join(difflib.unified_diff(original.decode().splitlines(True), replacement.decode().splitlines(True),
                   fromfile='a/tests/TestConstantPotentialForce.h', tofile='b/tests/TestConstantPotentialForce.h'))
    (PROOF / 'charge-fixture.patch').write_text(patch)
    candidates = [path for path in Path('/workspace/build').rglob(TEST) if path.is_file()]
    if len(candidates) != 1 or digest(candidates[0]) != summary['original_binary_sha256']:
        raise ValueError('unexpected original test executable')
    binary = candidates[0]
    saved = Path('/workspace/charge-fixture-original')
    shutil.copy2(binary, saved)
    record = dict(accepted=False, test=TEST, seed=20261210, original_header_sha256=HEADER_SHA,
                  original_binary_sha256=digest(binary), node=os.environ.get('SAI_BUILD_NODE'),
                  job=os.environ.get('SAI_BUILD_JOB'), installed_libraries=libraries,
                  change='Fix the unseeded 300 K velocity fixture; retain every original assertion and tolerance.')
    try:
        header.write_bytes(replacement)
        with (PROOF / 'charge-fixture-build.log').open('w') as output:
            subprocess.run(['/usr/bin/cmake', '--build', '/workspace/build', '--target', TEST,
                            '--parallel', os.environ.get('BUILD_JOBS', '6')],
                           stdout=output, stderr=subprocess.STDOUT, check=True)
        record['corrected_binary_sha256'] = digest(binary)
        with (PROOF / 'ctest-charge-fixed.log').open('w') as output:
            result = subprocess.run(['/usr/bin/ctest', '--test-dir', '/workspace/build',
                '--output-on-failure', '--timeout', '300', '--output-junit', str(PROOF / 'ctest-charge-fixed.xml'),
                '-R', '^' + TEST + '$'], stdout=output, stderr=subprocess.STDOUT)
        record['exit_code'] = result.returncode
        result.check_returncode()
        record['accepted'] = True
    finally:
        header.write_bytes(original)
        shutil.copy2(saved, binary)
        record.update(restored_header_sha256=digest(header), restored_binary_sha256=digest(binary),
                      installed_libraries_unchanged=all(digest(path) == sha for path, sha in libraries.items()))
        record['evidence_sha256'] = {name: digest(PROOF / name) for name in EVIDENCE if (PROOF / name).exists()}
        (PROOF / 'charge-fixture-qualification.json').write_text(json.dumps(record, indent=2) + '\n')
    validate(PROOF)


if __name__ == '__main__':
    main()
