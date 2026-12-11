"""Opt-in real-container regression; run inside an allocated SAI job.

Set SAI_TEST_CONTAINER_IMAGE to the existing minimal or application SIF and
SAI_TEST_CONTAINER_WORK to a new private directory below the job's results.
The test uses the production container policy and retains its JSON evidence.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from remote_controller import container_command


PROBE = r'''
import hashlib, json, os, pathlib, subprocess, sys
root = pathlib.Path('/work')
expected = json.loads(sys.argv[1])
environment = dict(os.environ, PATH='/opt/devtools/nvidia/cuda-12.9.1/bin:/usr/bin:/bin')
def run(argv, **kwargs):
    return subprocess.check_output(argv, cwd=root, env=environment, text=True, **kwargs).strip()
report = {'tools': {}}
for path, digest in expected.items():
    resolved = pathlib.Path(path).resolve(strict=True)
    assert hashlib.sha256(resolved.read_bytes()).hexdigest() == digest, path
    report['tools'][path] = str(resolved)
mounts = {line.split()[4]: line.split()[5].split(',')
          for line in pathlib.Path('/proc/self/mountinfo').read_text().splitlines()}
for path in ('/usr', '/bin', '/etc/alternatives'):
    assert 'ro' in mounts[path], (path, mounts.get(path))
assert '/etc' not in mounts and '/opt' not in mounts, mounts
report['system_mounts_readonly'] = True
report['image_etc_and_opt_preserved'] = True
# Exercise a hard-coded /bin tool and the host /bin/sh symlink.
(root / 'remove-me').write_text('temporary')
run(['/bin/sh', '-ec', '/bin/rm /work/remove-me; test ! -e /work/remove-me'])
# cc/c++ and yacc use alternatives; bison also reads its installed /usr data.
(root / 'hello.c').write_text('int main(void) { return 6 * 7 != 42; }\n')
(root / 'hello.cc').write_text('#include <vector>\nint main() { std::vector<int> v{6,7}; return v[0]*v[1] != 42; }\n')
for compiler, source in (('cc', 'hello.c'), ('c++', 'hello.cc')):
    run([compiler, source, '-o', compiler.replace('+', 'x') + '-test'])
    run(['/work/' + compiler.replace('+', 'x') + '-test'])
(root / 'parser.y').write_text('%{\n#include <stdio.h>\nint yylex(void); void yyerror(const char *s);\n%}\n%%\ninput: \'a\' { puts("yacc-ok"); };\n%%\nint yylex(void) { static int seen; return seen++ ? 0 : \'a\'; }\nvoid yyerror(const char *s) { (void)s; }\nint main(void) { return yyparse(); }\n')
run(['yacc', '-o', 'parser.c', 'parser.y'])
run(['cc', 'parser.c', '-o', 'parser'])
assert run(['/work/parser']) == 'yacc-ok'
report['cc_cxx_yacc_executed'] = True
banner = run(['nvcc', '--version'])
# The upstream CUDA predicate, executed by make with the real compiler output.
(root / 'Makefile').write_text('NEP_NVRTC_SUPPORTED := $(shell nvcc --version 2>/dev/null | awk \'/release/ {split($$5,v,"."); if (v[1]>11 || (v[1]==11 && v[2]+0>=5)) print "yes"}\')\nprobe:\n\t@printf "%s\\n" "$(NEP_NVRTC_SUPPORTED)"\n')
assert run(['make', '-s', 'probe']) == 'yes'
predicate = '/release/ {split($5,v,"."); if (v[1]>11 || (v[1]==11 && v[2]+0>=5)) print "yes"}'
for version, wanted in [('11.4', ''), ('11.5', 'yes'), ('12.9', 'yes')]:
    output = run(['awk', predicate], input='nvcc: NVIDIA (R) Cuda compiler driver\nCuda compilation tools, release ' + version + ', V' + version + '.86\n')
    assert output == wanted, (version, output)
report['nvcc'] = banner
report['upstream_make_awk_detection'] = 'yes'
(root / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, sort_keys=True))
'''


@unittest.skipUnless(os.environ.get("SAI_TEST_CONTAINER_IMAGE"), "requires an allocated SAI container job")
class ContainerSystemToolsTests(unittest.TestCase):
    def test_real_host_tools_and_alternatives_inside_shared_container(self):
        work = Path(os.environ["SAI_TEST_CONTAINER_WORK"]).resolve()
        work.mkdir(mode=0o700)
        paths = ("/bin/sh", "/bin/rm", "/usr/bin/awk", "/usr/bin/cc", "/usr/bin/c++", "/usr/bin/yacc")
        expected = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in paths}
        argv = container_command(os.environ["SAI_TEST_CONTAINER_IMAGE"],
            ["/usr/bin/python3", "-c", PROBE, json.dumps(expected)], jobs=1)
        argv[2:2] = ["--bind", f"{work}:/work:rw"]
        result = subprocess.run(argv, text=True, capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads((work / "report.json").read_text())
        self.assertEqual(report["upstream_make_awk_detection"], "yes")
        print(result.stdout)
