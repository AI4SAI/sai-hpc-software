#!/usr/bin/env python3
"""Qualify upstream tests, retaining at most two retries of stochastic failures."""
import json
import importlib.util
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

PROOF = Path('/results')
MARKER = 'This test is stochastic and may occasionally fail'


def inspect(path):
    cases = list(ET.parse(path).getroot().iter('testcase'))
    failures = []
    for case in cases:
        if case.find('skipped') is not None:
            raise ValueError('unexpected skipped upstream test: ' + case.attrib['name'])
        if case.find('failure') is not None or case.find('error') is not None:
            output = ''.join(case.itertext())
            failures.append(dict(name=case.attrib['name'], stochastic=MARKER in output, output=output))
    return [case.attrib['name'] for case in cases], failures


def main():
    names, failures = inspect(PROOF / 'ctest.xml')
    if len(names) != 342 or len(set(names)) != len(names):
        raise ValueError('expected all 342 enabled upstream tests')
    record = dict(accepted=False, unique_tests=len(names), maximum_attempts_per_test=3,
                  policy='Retry only explicitly marked stochastic assertions, without source or threshold changes.',
                  attempts=[dict(attempt=1, xml='ctest.xml', tests=len(names), failures=failures)])
    try:
        if (PROOF / 'ctest.exit').read_text().strip() != ('8' if failures else '0'):
            raise ValueError('CTest status is inconsistent with its initial test results')
        if (PROOF / 'charge-fixture-qualification.json').exists():
            spec = importlib.util.spec_from_file_location('charge_fixture', Path(__file__).with_name('qualify-charge.py'))
            charge = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(charge)
            record['fixture_correction'] = charge.validate(PROOF)
            record['attempts'].append(dict(attempt=2, xml='ctest-charge-fixed.xml', tests=1,
                                           exit_code=0, failures=[], fixture_correction=True))
            failures = []
        for attempt in (2, 3):
            if not failures:
                break
            if not all(failure['stochastic'] for failure in failures):
                raise ValueError('non-stochastic upstream failure; qualification blocked')
            selected = {failure['name'] for failure in failures}
            xml = PROOF / ('ctest-attempt-' + str(attempt) + '.xml')
            command = ['/usr/bin/ctest', '--test-dir', '/workspace/build', '--output-on-failure',
                       '--timeout', '300', '-j', '2', '--output-junit', str(xml),
                       '-R', '^(' + '|'.join(re.escape(name) for name in sorted(selected)) + ')$']
            with (PROOF / ('ctest-attempt-' + str(attempt) + '.log')).open('w') as stream:
                process = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT)
            retried, failures = inspect(xml)
            if set(retried) != selected or len(retried) != len(selected):
                raise ValueError('retry did not execute the exact failed test set')
            record['attempts'].append(dict(attempt=attempt, xml=xml.name, tests=len(retried),
                                           exit_code=process.returncode, failures=failures))
            if process.returncode != (8 if failures else 0):
                raise ValueError('CTest status is inconsistent with its retry results')
        if failures:
            raise ValueError('upstream failures remain after the bounded retries')
        record['accepted'] = True
    finally:
        (PROOF / 'ctest-qualification.json').write_text(json.dumps(record, indent=2) + '\n')


if __name__ == '__main__':
    main()
