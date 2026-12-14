"""Exercise OpenMM handoff and readback with real, local SquashFS payloads."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
RECIPE = REPO / 'deployment/openmm-8.6.1'
sys.path.insert(0, str(REPO / 'controller'))
import export_native
import remote_controller


def load(name):
    spec = importlib.util.spec_from_file_location('openmm_' + name, RECIPE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with patch.object(sys, 'path', list(sys.path)):
    build = load('build')
    with patch.dict(sys.modules, build=build):
        prepare = load('prepare')
    install = load('install')


def export_fixture(image, digest, destination, **kwargs):
    # Only the SIF partition offset is synthetic. Run the real inventory reader.
    return export_native.export_image(image, digest, destination, **kwargs,
                                      reader_factory=lambda path: export_native.SquashfsReader(path, 0))


class OpenMMSubmissionTests(unittest.TestCase):
    def test_native_candidates_use_separate_slurm_jobs_and_read_only_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            for partition, target, qos in (('4V100', '4v100-avx512', 'rush-1o2gpu'),
                                           ('16V100', '16v100-avx2', 'flood-1o2gpu'),
                                           ('8V100V0', '8v100v0-avx512', 'rush-1o2gpu')):
                run = project / 'runs' / ('fixture-' + partition)
                run.mkdir(parents=True)
                request = dict(identity=build.identity_for(target, {}), input=str(project / 'inputs'))
                with (patch.object(build, 'PROJECT', project),
                      patch.object(remote_controller, 'SAI_PROJECT_ROOT', project),
                      patch.object(build.subprocess, 'check_output', return_value='123;cluster\n') as submit,
                      contextlib.redirect_stdout(io.StringIO())):
                    build.schedule(run, request)
                script = run / 'job.sbatch'
                self.assertEqual(submit.call_args.args[0], ['sbatch', '--parsable', str(script)])
                subprocess.run(['bash', '-n', script], check=True)
                text = script.read_text()
                self.assertIn('#SBATCH --partition=' + partition, text)
                self.assertIn('#SBATCH --account=proj-sai-hpc-software', text)
                self.assertIn('#SBATCH --qos=' + qos, text)
                self.assertIn('#SBATCH --gpus-per-node=1', text)
                self.assertNotIn('--cpus-per-task', text)
                self.assertIn('srun --ntasks=1 --cpu-bind=cores', text)
                argv = build.container(run, request, ['bash', '/recipe/entry.sh', 'build'], overlay=run / 'work.ext3')
                self.assertIn(str(run / 'work.ext3'), argv)
                self.assertIn(str(project / 'inputs') + ':/input/fixed:ro', argv)
                self.assertEqual([arg for arg in argv if arg.endswith(':rw')], [str(run / 'results') + ':/results:rw'])


@unittest.skipUnless(shutil.which('mksquashfs') and shutil.which('unsquashfs'), 'SquashFS tools required')
class OpenMMDeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bundle = self.root / 'bundle'
        self.trial = self.root / 'trial'
        self.base = self.root / 'base.sif'
        self.base.write_bytes(b'minimal test base')
        for module, name, value in ((build, 'PROJECT', self.root), (build, 'BASE', self.base),
                                    (prepare, 'PROJECT', self.root), (install, 'PACKAGE', self.bundle),
                                    (install, 'export_image', export_fixture)):
            change = patch.object(module, name, value)
            change.start()
            self.addCleanup(change.stop)
        files = build.recipe_files()
        for index, target in enumerate(build.TARGET_NAMES):
            self.candidate(build.identity_for(target, files), files, str(100 + index))

    def candidate(self, identity, files, job):
        partition = identity['partition']
        run = self.root / 'runs' / ('fixture-' + partition)
        proof = run / 'results'
        (run / 'input').mkdir(parents=True)
        proof.mkdir()
        build.write(run / 'input/request.json', dict(identity=identity, recipe_files=files,
                    recipe=str(REPO), base=str(self.base), base_sha256=build.checksum(self.base)))
        (run / 'job.id').write_text(job)
        prefix = identity['install_prefix']
        source = run / 'rootfs'
        path = source / prefix.lstrip('/') / 'bin'
        path.mkdir(parents=True)
        path.parent.chmod(0o755)
        path.chmod(0o755)
        (path / 'openmm-python').write_text('#!/bin/sh\nexit 97\n')
        (path / 'openmm-python').chmod(0o755)
        (path / 'python').symlink_to('openmm-python')
        entry = dict(identity=identity, commands={'openmm-python': 'bin/openmm-python', 'python': 'bin/python'},
                     external_roots=['/opt/devtools/nvidia/cuda-12.4.1'],
                     runtime=dict(modules=['cuda/12.4.1'], prepend={'PATH': [prefix + '/bin']}, set={}))
        export_native.write_manifests([entry], source)
        image = run / ('openmm-8.6.1-' + partition + '.sif')
        subprocess.run(['mksquashfs', source, image, '-noappend', '-no-progress', '-processors', '1'],
                       check=True, stdout=subprocess.DEVNULL)
        image.chmod(0o444)
        digest = build.checksum(image)
        export_fixture(image, digest, run / 'extracted', prefixes=[prefix])
        routes = ['sif', 'extracted-layout', 'extracted-native']
        for stage in ['build', *routes]:
            build.write(proof / (stage + '-science.json'), dict(accepted=True, job=job,
                        prefix=str(run / 'extracted') if stage == 'extracted-native' else prefix,
                        source=identity['source_sha']))
        qualification = proof / 'ctest-qualification.json'
        build.write(qualification, dict(accepted=True, unique_tests=342, attempts=[dict(failures=[])]))
        build.write(proof / 'completed.json', dict(accepted=True, identity=identity, image=str(image),
                    image_sha256=digest, routes=routes, job=job, compile_job=job,
                    upstream_qualification_sha256=build.checksum(qualification)))

    def assemble(self):
        def accounting(job, partition):
            return dict(JobID=job, Partition=partition, State='COMPLETED', ExitCode='0:0')
        with patch.object(prepare, 'accounting', side_effect=accounting):
            prepare.prepare('fixture', self.bundle)
        return install.load_release()

    def test_offline_install_and_independent_readback(self):
        release = self.assemble()
        subprocess.run(['sha256sum', '--quiet', '-c', 'SHA256SUMS'], cwd=self.bundle, check=True)
        with contextlib.redirect_stdout(io.StringIO()):
            install.operate(release, self.trial, install=True)
        verify = ['bash', self.bundle / 'install.sh', '--verify', '--root', self.trial]
        result = subprocess.run(verify, cwd=self.root, capture_output=True, text=True, check=True)
        self.assertEqual(set(json.loads(result.stdout)['partitions']), {'4V100', '16V100', '8V100V0'})
        wrapper = self.trial / release['deliveries'][0]['identity']['install_prefix'].lstrip('/') / 'bin/openmm-python'
        wrapper.write_text('changed by another installer')
        with self.assertRaisesRegex(ValueError, 'payload'):
            install.operate(release, self.trial, install=True)
        self.assertEqual(wrapper.read_text(), 'changed by another installer')

    def test_conflicting_selector_blocks_all_extraction(self):
        release = self.assemble()
        module = self.trial / install.MODULE.relative_to('/')
        module.parent.mkdir(parents=True)
        module.write_text('previous installation')
        with self.assertRaisesRegex(ValueError, 'different module'):
            install.operate(release, self.trial, install=True)
        self.assertEqual(module.read_text(), 'previous installation')
        self.assertFalse((self.trial / 'opt/apps').exists())

    def test_reject_cross_partition_science_before_assembly(self):
        result = self.root / 'runs/fixture-4V100/results/sif-science.json'
        row = json.loads(result.read_text())
        row['prefix'] = row['prefix'].replace('4V100', '16V100')
        build.write(result, row)
        with self.assertRaisesRegex(ValueError, 'scientific acceptance'):
            self.assemble()
        self.assertFalse(self.bundle.exists())
