"""Run bounded diagnostics inside the original overlay, restoring the test afterwards."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


proof = Path('/results/charge-diagnostic')
proof.mkdir()
header = Path('/workspace/source/tests/TestConstantPotentialForce.h')
original = header.read_bytes()
candidates = [path for path in Path('/workspace/build').rglob('TestCpuConstantPotentialForce') if path.is_file()]
if len(candidates) != 1:
    raise ValueError('expected a single CPU constant-potential test executable')
binary = candidates[0]
saved = Path('/workspace/original-TestCpuConstantPotentialForce')
shutil.copy2(binary, saved)
request = json.loads(Path('/input/job/request.json').read_text())
prefix = Path(request['identity']['install_prefix'])
libraries = {str(path): digest(path) for path in prefix.rglob('*.so')}
record = dict(original_header_sha256=hashlib.sha256(original).hexdigest(),
              original_binary_sha256=digest(binary), installed_libraries=libraries, runs=[],
              hostname=os.uname().nodename)


def execute_test(name, seed=None):
    environment = dict(os.environ)
    if seed is not None:
        environment['OPENMM_DIAGNOSTIC_SEED'] = str(seed)
    with (proof / (name + '.log')).open('w') as output:
        result = subprocess.run([str(binary), 'single'], env=environment, stdout=output,
                                stderr=subprocess.STDOUT, timeout=300)
    record['runs'].append(dict(name=name, seed=seed, exit_code=result.returncode))
    (proof / 'summary.json').write_text(json.dumps(record, indent=2) + '\n')


try:
    for index in range(1, 4):
        execute_test('original-' + str(index))
    text = original.decode()
    old = '    testContext.setVelocitiesToTemperature(300);'
    if text.count(old) != 1:
        raise ValueError('unexpected velocity fixture')
    text = text.replace('#include <iostream>', '#include <iostream>\n#include <cstdlib>')
    text = text.replace(old, '''    const int diagnosticSeed = std::atoi(std::getenv("OPENMM_DIAGNOSTIC_SEED"));
    testContext.setVelocitiesToTemperature(300, diagnosticSeed);''')
    old = '    testForce->getCharges(testContext, charges1);'
    if text.count(old) != 1:
        raise ValueError('unexpected charge-update fixture')
    text = text.replace(old, old + '''
    int unchangedCount = 0;
    double maximumChange = 0.0;
    for (int i = 0; i < 300; i++) {
        if (charges1[i] == charges0[i]) unchangedCount++;
        maximumChange = std::max(maximumChange, std::abs(charges1[i] - charges0[i]));
    }
    cout << "CHARGE_UPDATE seed=" << diagnosticSeed << " method=" << method
         << " preconditioner=" << usePreconditioner << " unchanged=" << unchangedCount
         << " maximumChange=" << std::setprecision(17) << maximumChange << endl;''')
    header.write_text(text)
    (proof / 'instrumented-header.diff').write_text(subprocess.check_output(
        ['git', '-C', '/workspace/source', 'diff', '--', 'tests/TestConstantPotentialForce.h'], text=True))
    with (proof / 'build.log').open('w') as output:
        subprocess.run(['/usr/bin/cmake', '--build', '/workspace/build', '--target',
                        'TestCpuConstantPotentialForce', '--parallel', os.environ['BUILD_JOBS']],
                       check=True, stdout=output, stderr=subprocess.STDOUT)
    for seed in (1, 2, 20261210):
        execute_test('seed-' + str(seed), seed)
finally:
    header.write_bytes(original)
    shutil.copy2(saved, binary)
    record.update(restored_header_sha256=digest(header), restored_binary_sha256=digest(binary),
                  installed_libraries_unchanged=all(digest(Path(path)) == sha for path, sha in libraries.items()))
    (proof / 'summary.json').write_text(json.dumps(record, indent=2) + '\n')
