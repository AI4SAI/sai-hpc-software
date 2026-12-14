#!/usr/bin/env python3
"""Use the shared native Python-stack permission restoration before Squashfs."""
import json
import os
from pathlib import Path
import sys
sys.path.insert(0, '/control')
from md_packaging import prepare

if os.environ.get('LD_PRELOAD'):
    raise ValueError('real permission restoration requires no fakeroot preload')
identity = json.loads(Path('/input/job/request.json').read_text())['identity']
record = prepare('/workspace/export', [identity])
Path('/results/pack-permissions.json').write_text(json.dumps(record, indent=2) + '\n')
print(json.dumps(record))
