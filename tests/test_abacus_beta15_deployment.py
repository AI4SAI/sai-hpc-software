"""Reuse native-install integrity cases for the beta15 SIF delivery path."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import test_abacus_deployment as baseline

PACKAGE = Path(__file__).resolve().parents[1] / 'deployment/abacus-3.11.0-beta15'
SPEC = importlib.util.spec_from_file_location('abacus_beta15_install', PACKAGE / 'install.py')
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)


class AbacusBeta15DeploymentTests(baseline.AbacusDeploymentTests):
    def setUp(self):
        binding = patch.object(baseline, 'deploy', deploy)
        binding.start(); self.addCleanup(binding.stop)
        super().setUp()
        origin = patch.object(deploy, 'ORIGIN', self.project)
        origin.start(); self.addCleanup(origin.stop)
        for delivery in self.release['deliveries']:
            publication_path = self.project / delivery['publication']
            publication = json.loads(publication_path.read_text())
            delivery['origin_image'] = publication['artifact']
            publication['native_export']['image_sha256'] = delivery['image_sha256']
            for value in publication.values():
                if isinstance(value, dict) and 'artifact_sha256' in value:
                    value['identity'] = publication['identity']
            publication_path.write_text(json.dumps(publication))
            delivery['publication_sha256'] = deploy.digest(publication_path)
            xc = dict(verified=True, identity=publication['identity'],
                      image_sha256=delivery['image_sha256'], cases={})
            for name in ('pbe', 'lda', 'hse'):
                xc['cases'][name] = dict(energy_error_ev=0.0, force_error_ev_angstrom=0.0,
                    stress_error_kbar=0.0, results={device: dict(audit=[dict(
                        library='/opt/devtools/libxc/7.2.1/4V100/cuda-gnu13/lib/libxc.so.15',
                        host_calls=1, device_calls=int(device == 'gpu'))]) for device in ('cpu', 'gpu')})
            xc_path = self.project / 'xc.json'
            xc_path.write_text(json.dumps(xc))
            delivery.update(gpu_xc=xc_path.name, gpu_xc_sha256=deploy.digest(xc_path))
            for spec in delivery['installations']:
                source = self.project / spec['source'] / 'share/sai/manifest.json'
                destination = self.project / 'public-manifest.json'
                shutil.copyfile(source, destination)
                spec['manifest'] = destination.name
        self.refresh_plan_hash()

    def refresh_plan_hash(self):
        (self.package / 'release.json').write_text(json.dumps(self.release))
        path = self.package / 'runtime-plan.json'
        plan = json.loads(path.read_text())
        plan['release_sha256'] = deploy.digest(self.package / 'release.json')
        path.write_text(json.dumps(plan))

    def extract(self, image, files, destination):
        self.assertFalse((self.physical / deploy.MODULE.relative_to('/')).exists())
        spec, = self.release['deliveries'][0]['installations']
        for row in files:
            source = self.project / spec['source'] / row['path']
            target = destination / row['path']
            shutil.copyfile(source, target)
            target.chmod(row['mode'])

    def install(self):
        with patch.object(deploy, 'extract_files', side_effect=self.extract), contextlib.redirect_stdout(io.StringIO()):
            deploy.install(self.release, self.project, self.physical)

    def test_symlink_ancestor_and_unlisted_files_are_rejected(self):
        (self.physical / 'opt').symlink_to(self.project, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.install()
        self.assertFalse((self.project / 'apps').exists())

    def test_changed_image_prevents_any_installation(self):
        (self.project / 'fixture.sif').write_bytes(b'changed SIF')
        with self.assertRaisesRegex(ValueError, 'SIF changed'):
            self.install()
        self.assertEqual(list(self.physical.iterdir()), [])

    def test_check_uses_public_evidence_without_restricted_native_source(self):
        (self.project / 'export').rename(self.root / 'restricted-export')
        with contextlib.redirect_stdout(io.StringIO()):
            deploy.preflight(self.release, self.project, self.physical)
        self.assertEqual(list(self.physical.iterdir()), [])

    def test_acceptance_for_a_different_image_or_identity_is_rejected(self):
        row = self.release['deliveries'][0]
        path = self.project / row['publication']
        publication = json.loads(path.read_text())
        publication['gpu_features']['identity'] = dict(partition='different')
        path.write_text(json.dumps(publication))
        row['publication_sha256'] = deploy.digest(path)
        self.refresh_plan_hash()
        with self.assertRaisesRegex(ValueError, 'incomplete acceptance'):
            self.install()
        self.assertEqual(list(self.physical.iterdir()), [])

    def test_subset_requires_explicit_pending_partition_accounting(self):
        release = dict(deliveries=[dict(partition='4V100')],
                       pending_partitions=['16V100', '8V100V0', 'DSPRHBM'])
        deploy.validate_coverage(release)
        release['pending_partitions'].remove('16V100')
        with self.assertRaisesRegex(ValueError, 'partition accounting'):
            deploy.validate_coverage(release)

    def test_gpu_xc_host_only_evidence_is_rejected_before_install(self):
        delivery = self.release['deliveries'][0]
        path = self.project / delivery['gpu_xc']
        evidence = json.loads(path.read_text())
        evidence['cases']['pbe']['results']['gpu']['audit'][0]['device_calls'] = 0
        path.write_text(json.dumps(evidence))
        delivery['gpu_xc_sha256'] = deploy.digest(path)
        self.refresh_plan_hash()
        with self.assertRaisesRegex(ValueError, 'actual host/device'):
            self.install()
        self.assertEqual(list(self.physical.iterdir()), [])



class InheritedQualificationTests(unittest.TestCase):
    def test_inheritance_rejects_changed_image_inventory_reference_or_module(self):
        import copy
        import sys
        spec = importlib.util.spec_from_file_location('beta15_verify', PACKAGE / 'verify-rehearsal.py')
        verifier = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'install': deploy}):
            spec.loader.exec_module(verifier)
        delivery = dict(partition='4V100', image_sha256='image', installations=[dict(prefix='/opt/test')],
                        publication_sha256='science', gpu_xc_sha256='xc')
        arguments = [delivery, copy.deepcopy(delivery), {'files': ['library']}, {'files': ['library']},
                     {'cases': ['pw']}, {'cases': ['pw']}, 'module', 'module']
        verifier.require_same_qualification(*arguments)
        for index in (1, 3, 5, 7):
            changed = copy.deepcopy(arguments)
            if index == 1:
                changed[index]['image_sha256'] = 'changed'
            elif isinstance(changed[index], dict):
                changed[index]['extra'] = 'changed'
            else:
                changed[index] = 'changed'
            with self.subTest(field=index), self.assertRaises(ValueError):
                verifier.require_same_qualification(*changed)
