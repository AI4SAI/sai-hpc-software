"""Upstream stochastic retries must preserve evidence and never hide failures."""
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('openmm_qualification', REPO / 'deployment/openmm-8.6.1/qualify-tests.py')
QUALIFY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(QUALIFY)


def junit(path, names, failure=None):
    suite = ET.Element('testsuite')
    for index, name in enumerate(names):
        case = ET.SubElement(suite, 'testcase', name=name)
        if index == 0 and failure:
            ET.SubElement(case, 'failure', message='')
            ET.SubElement(case, 'system-out').text = failure
    ET.ElementTree(suite).write(path)
    if path.name == 'ctest.xml':
        (path.parent / 'ctest.exit').write_text('8' if failure else '0')


class OpenMMQualificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.proof = Path(self.temp.name)
        self.names = ['TestReferenceBrownianIntegrator'] + ['Test' + str(i) for i in range(341)]
        self.context = patch.object(QUALIFY, 'PROOF', self.proof)
        self.context.start()
        self.addCleanup(self.context.stop)

    def record(self):
        return json.loads((self.proof / 'ctest-qualification.json').read_text())

    def test_successful_suite_is_not_repeated(self):
        junit(self.proof / 'ctest.xml', self.names)
        with patch.object(QUALIFY.subprocess, 'run') as run:
            QUALIFY.main()
            run.assert_not_called()
        self.assertTrue(self.record()['accepted'])

    def test_failed_process_cannot_pass_with_clean_junit(self):
        junit(self.proof / 'ctest.xml', self.names)
        (self.proof / 'ctest.exit').write_text('1')
        with self.assertRaisesRegex(ValueError, 'CTest status'):
            QUALIFY.main()
        self.assertFalse(self.record()['accepted'])

    def test_fixture_record_cannot_override_unrelated_failure(self):
        junit(self.proof / 'ctest.xml', self.names, 'unrelated deterministic failure')
        (self.proof / 'charge-fixture-qualification.json').write_text('{"accepted": true}')
        with patch.object(QUALIFY.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'original failure'):
                QUALIFY.main()
            run.assert_not_called()
        self.assertFalse(self.record()['accepted'])

    def test_changed_fixture_evidence_blocks_qualification(self):
        names = ['TestCpuConstantPotentialForce', *self.names[1:]]
        junit(self.proof / 'ctest.xml', names,
              'exception: Assertion failure at TestConstantPotentialForce.h:1107')
        source_sha = 'e023ff074ae8e0c9da0f5b395ed37bf88dfbe4e4a41ce2400ddfc3f5728ff274'
        (self.proof / 'charge-fixture-qualification.json').write_text(json.dumps(dict(
            accepted=True, original_header_sha256=source_sha, seed=20261210, exit_code=0,
            installed_libraries_unchanged=True, restored_header_sha256=source_sha,
            original_binary_sha256='a' * 64, restored_binary_sha256='a' * 64,
            evidence_sha256={'ctest.xml': '0' * 64})))
        with patch.object(QUALIFY.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'evidence changed'):
                QUALIFY.main()
            run.assert_not_called()
        self.assertFalse(self.record()['accepted'])
        self.assertEqual(len(self.record()['attempts']), 1)

    def test_deterministic_failure_blocks_without_retry(self):
        junit(self.proof / 'ctest.xml', self.names, 'CUDA_ERROR_UNSUPPORTED_PTX_VERSION')
        with patch.object(QUALIFY.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'non-stochastic'):
                QUALIFY.main()
            run.assert_not_called()
        self.assertFalse(self.record()['accepted'])

    def retry(self, command, *, fails):
        output = Path(command[command.index('--output-junit') + 1])
        junit(output, [self.names[0]], QUALIFY.MARKER if fails else None)
        return SimpleNamespace(returncode=8 if fails else 0)

    def test_stochastic_recovery_retains_original_failure(self):
        junit(self.proof / 'ctest.xml', self.names, QUALIFY.MARKER)
        original = (self.proof / 'ctest.xml').read_bytes()
        with patch.object(QUALIFY.subprocess, 'run', side_effect=lambda cmd, **kw: self.retry(cmd, fails=False)) as run:
            QUALIFY.main()
            self.assertEqual(run.call_count, 1)
        self.assertEqual((self.proof / 'ctest.xml').read_bytes(), original)
        self.assertTrue(self.record()['accepted'])
        self.assertEqual(len(self.record()['attempts'][0]['failures']), 1)
        self.assertEqual(self.record()['attempts'][1]['failures'], [])

    def test_repeated_stochastic_failure_stops_at_three_attempts(self):
        junit(self.proof / 'ctest.xml', self.names, QUALIFY.MARKER)
        with patch.object(QUALIFY.subprocess, 'run', side_effect=lambda cmd, **kw: self.retry(cmd, fails=True)) as run:
            with self.assertRaisesRegex(ValueError, 'bounded retries'):
                QUALIFY.main()
            self.assertEqual(run.call_count, 2)
        self.assertFalse(self.record()['accepted'])
        self.assertEqual(len(self.record()['attempts']), 3)


if __name__ == '__main__':
    unittest.main()
