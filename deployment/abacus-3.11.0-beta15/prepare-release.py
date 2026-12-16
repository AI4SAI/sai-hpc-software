#!/usr/bin/env python3
"""Freeze the accepted beta15 images and evidence in a readable admin package."""
from datetime import datetime, timezone
import argparse
import json
from pathlib import Path
import shutil
import sys

sys.dont_write_bytecode = True
import install as deployment

RUNS = {
    '4V100': 'abacus-b15-xc721-r1-4v100',
    '8V100V0': 'abacus-b15-xc721-r1-8v100v0',
    'DSPRHBM': 'abacus-b15-xc721-r1-dsprhbm',
    '16V100': 'abacus-b15-xc721-r1-16v100',
}
XC = {'4V100': 'abacus-b15-xc721-r1-4v100-xc-after-3671746',
      '8V100V0': 'abacus-b15-xc721-r1-8v100v0-xc-after-3671756',
      '16V100': 'abacus-b15-xc721-r1-16v100-xc-after-3671763'}



def copy(source, destination, expected):
    deployment.plain(source)
    deployment.plain(destination)
    deployment.require(deployment.digest(source) == expected, 'source changed: ' + str(source))
    deployment.directories(destination.parent)
    if destination.exists():
        deployment.require(deployment.digest(destination) == expected, 'existing handoff differs')
    else:
        temporary = destination.with_name('.' + destination.name + '.incoming')
        with source.open('rb') as incoming, temporary.open('xb') as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
        deployment.require(deployment.digest(temporary) == expected, 'handoff copy differs')
        temporary.chmod(0o444)
        temporary.rename(destination)
    destination.chmod(0o444)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--partitions', nargs='+', choices=deployment.PARTITIONS, required=True)
    args = parser.parse_args()
    deployment.require(len(args.partitions) == len(set(args.partitions)), 'duplicate partition')
    package, origin = deployment.PACKAGE, deployment.ORIGIN
    deployment.require(not (package / 'release.json').exists(), 'release is already frozen')
    deliveries, plans = [], []
    for partition in args.partitions:
        build_run = RUNS[partition]
        image = Path((origin / 'runs' / build_run / 'artifact.path').read_text().strip())
        publication = image.with_suffix('.json')
        record = json.loads(publication.read_text())
        expected_image = record['sha256']
        identity = record['identity']
        names = ['multinode_runtime', 'benchmark_pw', 'benchmark_hse', 'benchmark_deepks']
        if partition != 'DSPRHBM':
            names.append('gpu_features')
        deployment.require(record['build_verified'] is True and all(
            record[name]['verified'] is True and record[name]['identity'] == identity and
            record[name]['artifact_sha256'] == expected_image for name in names),
            'incomplete scientific acceptance')
        export_path = origin / 'tasks/abacus-beta15-libxc721-20261215/native' / (partition + '.json')
        export = json.loads(export_path.read_text())
        record['native_export'] = export
        record['verified'] = True
        record['qualification_scope'] = 'SIF science and native export; see separate private installation report'
        record['origin_record_sha256'] = deployment.digest(publication)
        copy(publication, package / 'evidence' / (partition + '-original-record.json'),
             record['origin_record_sha256'])
        xc_fields = {}
        if partition != 'DSPRHBM':
            xc_path = origin / 'runtime-tests' / XC[partition] / 'result/evidence.json'
            xc = json.loads(xc_path.read_text())
            deployment.verify_xc(xc, identity, expected_image)
            xc_relative = 'evidence/' + partition + '-gpu-xc.json'
            copy(xc_path, package / xc_relative, deployment.digest(xc_path))
            xc_fields = dict(gpu_xc=xc_relative, gpu_xc_sha256=deployment.digest(xc_path))
        deployment.require(identity['partition'] == partition and identity['source_sha'] == deployment.SOURCE
                           and identity['build_id'] == deployment.BUILD_ID, 'wrong release identity')
        deployment.require(export['roundtrip_verified'] is True
                           and export['image_sha256'] == record['sha256'] == expected_image,
                           'native export is not accepted')
        image = Path(record['artifact'])
        receipt, = export['receipt']['installations']
        source = Path(export['directory']) / receipt['path']
        manifest_path = source / 'share/sai/manifest.json'
        manifest = deployment.pinned(manifest_path, receipt['manifest_sha256'])
        deployment.require(manifest['entry']['identity'] == identity, 'export identity mismatch')
        spec = dict(prefix=identity['install_prefix'], identity=identity,
                    source=str(source.relative_to(origin)), manifest='evidence/' + partition + '-manifest.json',
                    manifest_sha256=receipt['manifest_sha256'])
        rows, omitted = deployment.runtime_records(manifest, spec)
        deployment.verify_records(source, {r['path']: r for r in rows}, subset=True)
        public_image = package / 'images' / (partition + '.sif')
        public_record = package / 'evidence' / (partition + '-publication.json')
        copy(image, public_image, expected_image)
        with public_record.open('x') as stream:
            json.dump(record, stream, indent=2, sort_keys=True); stream.write('\n')
        public_record.chmod(0o444)
        copy(manifest_path, package / spec['manifest'], receipt['manifest_sha256'])
        deliveries.append(dict(partition=partition, build_run=publication.stem,
                               publication=str(public_record.relative_to(package)),
                               publication_sha256=deployment.digest(public_record),
                               image=str(public_image.relative_to(package)), origin_image=str(image),
                               image_sha256=expected_image, image_bytes=image.stat().st_size,
                               installations=[spec], **xc_fields))
        plans.append(dict(prefix=spec['prefix'], identity=identity, manifest_sha256=spec['manifest_sha256'],
                          files=rows, omitted_summary=deployment.omission_summary(omitted)))
        print(partition + ': pinned accepted SIF and runtime inventory', flush=True)
    release = dict(schema=1, version=deployment.VERSION, generated_at=datetime.now(timezone.utc).isoformat(),
                   module_sha256=deployment.digest(package / deployment.MODULE.name), deliveries=deliveries,
                   pending_partitions=sorted(set(deployment.PARTITIONS) - set(args.partitions)))
    with (package / 'release.json').open('x') as stream:
        json.dump(release, stream, indent=2, sort_keys=True); stream.write('\n')
    plan = dict(schema=1, policy=deployment.POLICY, release_sha256=deployment.digest(package / 'release.json'),
                installations=plans)
    with (package / 'runtime-plan.json').open('x') as stream:
        json.dump(plan, stream, indent=2, sort_keys=True); stream.write('\n')
    for name in ('release.json', 'runtime-plan.json'):
        (package / name).chmod(0o444)
    deployment.preflight(deployment.load_release(), package)
    print('Candidate package assembled; private installation qualification still required. Public /opt untouched.')


if __name__ == '__main__':
    main()
