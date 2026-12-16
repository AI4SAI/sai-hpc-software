import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE=Path(__file__).resolve().parents[1]/'deployment/libxc-7.2.1'


def load(name,filename):
    sys.path.insert(0,str(PACKAGE))
    try:
        spec=importlib.util.spec_from_file_location(name,PACKAGE/filename)
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(PACKAGE))


build=load('libxc_sif_build','build.py')
export=load('libxc_sif_export','export.py')
inventory=load('libxc_sif_inventory','inventory.py')
resume_cache=load('libxc_resume_cache','resume_cache.py')


class LibxcSifTests(unittest.TestCase):
    def test_cuda_only_export_and_relative_partition_link_are_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'trial'
            source=Path(temp)/'source'
            (source/'cuda-gnu13/lib').mkdir(parents=True)
            (source/'cuda-gnu13/lib/libxc.so').write_text('accepted CUDA library')
            entry={'partition':'8A100M40','prefix':'/opt/devtools/libxc/7.2.1/8A100M40',
                   'backends':['cuda'],'cpu_model':'CPU-A','image':'/image.sif',
                   'sha256':'digest','payload':inventory.inventory(source)}
            release={'status':'accepted','version':'7.2.1','entries':[entry],
                     'partition_links':{'8A100M80':'8A100M40'}}
            def unpack(argv,check):
                self.assertEqual(argv[-1],entry['prefix'].lstrip('/')+'/cuda-gnu13')
                output=Path(argv[argv.index('-d')+1])/entry['prefix'].lstrip('/')
                import shutil
                shutil.copytree(source,output)
            with patch.object(export,'checksum',return_value='digest'), \
                 patch.object(export.subprocess,'check_output',return_value='1|x|x|123-456|FS (Squashfs/*System/amd64)'), \
                 patch.object(export.subprocess,'run',side_effect=unpack) as run:
                export.export_release(release,root)
                export.export_release(release,root)
                self.assertEqual(run.call_count,1)
                base=root/'opt/devtools/libxc/7.2.1'
                self.assertFalse((base/'8A100M40/cpu-gnu13').exists())
                self.assertEqual((base/'8A100M80').readlink(),Path('8A100M40'))
                self.assertEqual((base/'8A100M80/cuda-gnu13/lib/libxc.so').read_text(),'accepted CUDA library')
                (base/'8A100M80').unlink()
                (base/'8A100M80').symlink_to('../wrong')
                with self.assertRaisesRegex(ValueError,'different existing partition link'):
                    export.export_release(release,root)
                self.assertEqual((base/'8A100M80').readlink(),Path('../wrong'))

    def test_partition_reuse_requires_qualified_source_and_no_duplicate_build(self):
        aliases={'8A100M80':'8A100M40'}
        for entries in [[],[{'partition':'8A100M40'},{'partition':'8A100M80'}]]:
            with self.assertRaisesRegex(ValueError,'invalid partition reuse'):
                export.check_links(entries,aliases)
        export.check_links([{'partition':'8A100M40'}],aliases)
        with self.assertRaisesRegex(ValueError,'invalid partition reuse'):
            export.check_links([{'partition':'4V100'}],{'8A100M80':'4V100'})

    def test_two_gpu_build_requests_matching_cpu_and_compiler_resources(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'runs').mkdir()
            args=SimpleNamespace(partition='8V100V0',run_id='parallel',input=root,
                                 test_env=root,gpus=2,jobs=6,exclude='8v100v0n12')
            with patch.object(build,'PROJECT',root), patch.object(build,'source_inputs',return_value=''), \
                 patch.object(build,'recipe_files',return_value={}), patch.object(build,'private_scratch'), \
                 patch.object(build.subprocess,'check_output',return_value='123\n'):
                build.submit(args)
            run=root/'runs/parallel-8V100V0'
            script=(run/'job.sbatch').read_text()
            self.assertIn('#SBATCH --gpus-per-node=2',script)
            self.assertNotIn('#SBATCH --cpus-per-task=',script)
            self.assertIn('--cpus-per-task=12',script)
            self.assertEqual(json.loads((run/'input/request.json').read_text())['build_jobs'],6)
            args.jobs=7
            with self.assertRaisesRegex(ValueError,'memory budget'):
                build.submit(args)

    def test_incremental_resume_requires_passed_cpu_but_not_unfinished_cuda_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp)
            (run/'results').mkdir()
            (run/'job.id').write_text('123\n')
            cpu=json.dumps({'lscpu':[{'field':'Model name:','data':'CPU-A'}]})
            (run/'results/cpu.json').write_text(cpu)
            (run/'results/cpu-ctest.xml').write_text('<testsuite><testcase/></testsuite>')
            (run/'results/cpu-CMakeCache.txt').write_text('completed CPU build')
            with patch.object(build.subprocess,'check_output',side_effect=['TIMEOUT\n',cpu]):
                self.assertEqual(build.check_recovery(run,{'partition':'8V100V0'},unfinished=True),'123')
            (run/'results/completed.json').write_text('{}')
            with patch.object(build.subprocess,'check_output',side_effect=['COMPLETED\n',cpu]):
                with self.assertRaisesRegex(ValueError,'already qualified'):
                    build.check_recovery(run,{'partition':'8V100V0'},unfinished=True)

    def test_incremental_resume_rejects_wrong_cached_source(self):
        with tempfile.TemporaryDirectory() as temp:
            cache=Path(temp)/'CMakeCache.txt'
            cache.write_text('CMAKE_HOME_DIRECTORY:INTERNAL=/other/source\n')
            with self.assertRaisesRegex(ValueError,'CMAKE_HOME_DIRECTORY'):
                resume_cache.validate(cache,'/opt/devtools/libxc/7.2.1/8V100V0/cuda-gnu13')

    def test_recovery_refuses_a_running_original(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp)
            (run/'job.id').write_text('123\n')
            with patch.object(build.subprocess,'check_output',return_value='RUNNING\n'):
                with self.assertRaisesRegex(ValueError,'must have terminated'):
                    build.check_recovery(run,{'partition':'4V100'})

    def test_recovery_requires_matching_cpu_and_successful_upstream_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp)
            (run/'results').mkdir()
            (run/'job.id').write_text('123\n')
            cpu=json.dumps({'lscpu':[{'field':'Model name:','data':'CPU-A'}]})
            other=json.dumps({'lscpu':[{'field':'Model name:','data':'CPU-B'}]})
            (run/'results/cpu.json').write_text(cpu)
            with patch.object(build.subprocess,'check_output',side_effect=['FAILED\n',other]):
                with self.assertRaisesRegex(ValueError,'CPU differs'):
                    build.check_recovery(run,{'partition':'DSPRHBM'})
            for marker in ['<failure/>','<skipped/>','<error/>']:
                (run/'results/cpu-ctest.xml').write_text('<testsuite><testcase>'+marker+'</testcase></testsuite>')
                with patch.object(build.subprocess,'check_output',side_effect=['FAILED\n',cpu]):
                    with self.assertRaisesRegex(ValueError,'upstream tests'):
                        build.check_recovery(run,{'partition':'DSPRHBM'})
            (run/'results/cpu-ctest.xml').write_text('<testsuite><testcase/></testsuite>')
            (run/'results/cpu-CMakeCache.txt').write_text('completed build')
            with patch.object(build.subprocess,'check_output',side_effect=['FAILED\n',cpu]):
                self.assertEqual(build.check_recovery(run,{'partition':'DSPRHBM'}),'123')

    def test_requalification_refuses_failed_build_acceptance(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp)
            (run/'results/build-accept').mkdir(parents=True)
            (run/'results/build-accept/PASS').write_text('FAIL')
            with patch.object(build,'checksum',return_value='digest'), patch.object(build,'execute') as execute:
                with self.assertRaisesRegex(ValueError,'build acceptance missing'):
                    build.qualify_image(run,{},Path('/unused.sif'),'digest')
                execute.assert_not_called()

    def test_requalification_refuses_different_native_cpu(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp)
            (run/'results/build-accept').mkdir(parents=True)
            (run/'results/build-accept/PASS').write_text('PASS')
            (run/'results/cpu.json').write_text(json.dumps({'lscpu':[{'field':'Model name:','data':'CPU-A'}]}))
            live=json.dumps({'lscpu':[{'field':'Model name:','data':'CPU-B'}]})
            with patch.object(build,'checksum',return_value='digest'), patch.object(build.subprocess,'check_output',return_value=live), patch.object(build,'execute') as execute:
                with self.assertRaisesRegex(ValueError,'CPU differs'):
                    build.qualify_image(run,{},Path('/unused.sif'),'digest')
                execute.assert_not_called()

    def test_final_prefix_is_not_hidden_by_host_devtools(self):
        run=Path('/org/org-open-sai/proj-sai-hpc-software/runs/libxc-test')
        request={'input':'/tmp/libxc-input','test_env':'/tmp/libxc-testenv','partition':'16V100'}
        command=build.container(run,request,['bash','/recipe/entry.sh','build'],overlay=run/'work.ext3')
        binds=[command[i+1] for i,word in enumerate(command[:-1]) if word=='--bind']
        self.assertNotIn('/opt/devtools:/opt/devtools:ro',binds)
        self.assertIn(build.LOCK['gcc']+':'+build.LOCK['gcc']+':ro',binds)
        self.assertIn(build.LOCK['cuda']+':'+build.LOCK['cuda']+':ro',binds)
        self.assertIn(str(run/'results')+':/results:rw',binds)
        self.assertTrue(all(b.endswith(':ro') or b==str(run/'results')+':/results:rw' for b in binds))
        self.assertIn('--containall',command)
        self.assertIn('--no-home',command)
        self.assertIn('none',command)

    def test_payload_link_cannot_escape_export(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'file').write_text('payload')
            (root/'link').symlink_to('file')
            rows=inventory.inventory(root)
            self.assertEqual(rows[-1]['target'],'file')
            (root/'link').unlink()
            (root/'link').symlink_to('/etc/passwd')
            with self.assertRaisesRegex(ValueError,'nonlocal link'):
                inventory.inventory(root)

    def test_unaccepted_release_cannot_be_installed(self):
        with self.assertRaisesRegex(ValueError,'unaccepted release'):
            export.check_release({'status':'pending','version':'7.2.1','entries':[]})

    def test_conflicting_existing_prefix_prevents_extraction(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            target=root/'opt/devtools/libxc/7.2.1/DSPRHBM'
            target.mkdir(parents=True)
            (target/'owner-data').write_text('keep')
            entry={'partition':'DSPRHBM','prefix':'/opt/devtools/libxc/7.2.1/DSPRHBM',
                   'cpu_model':'test-cpu','image':'/unused.sif','sha256':'0'*64,'payload':[]}
            release={'status':'accepted','version':'7.2.1','entries':[entry]}
            with patch.object(export,'checksum',return_value='0'*64), patch.object(export.subprocess,'run') as run:
                with self.assertRaisesRegex(ValueError,'different existing installation'):
                    export.export_release(release,root)
                run.assert_not_called()
            self.assertEqual((target/'owner-data').read_text(),'keep')

    def test_cuda_module_does_not_advertise_cpu_partition(self):
        entries=[{'partition':'DSPRHBM','cpu_model':'CPU'},{'partition':'8A100M40','cpu_model':'GPU host'}]
        text=export.module_text(entries,'cuda')
        self.assertNotIn('["DSPRHBM"]',text)
        self.assertIn('["8A100M40"]',text)


if __name__=='__main__':
    unittest.main()
