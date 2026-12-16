"""Retain high-precision upstream OFR2 references without changing acceptance."""
import argparse
import json
from pathlib import Path
import sys

import numpy as np

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--source', required=True, type=Path)
parser.add_argument('--cpu', required=True, type=Path)
parser.add_argument('--device', required=True, type=Path)
parser.add_argument('--output', required=True, type=Path)
args = parser.parse_args()
sys.path.insert(0, str(args.source/'scripts/sympy2c'))
from eval_reference import evaluate

cpu, device = np.load(args.cpu), np.load(args.device)
# The first and last exact-zero-gradient rows of check_grid.py.
densities = np.logspace(-8, 1, 11)[[0, -1]]
report = {'purpose': 'diagnostic only; the strict CPU/device release gate is unchanged',
          'source': str(args.source), 'cpu': str(args.cpu), 'device': str(args.device),
          'precisions': [50, 100, 200], 'cases': []}
for spin in (1, 2):
    rho = [[float(d)/spin]*spin for d in densities]
    sigma = [[0.]*(1 if spin == 1 else 3)]*2
    lapl = [[0.]*spin]*2
    tau = [[2.5*r**(5/3) for r in row] for row in rho]
    spin_name = 'unpolarized' if spin == 1 else 'polarized'
    for precision in report['precisions']:
        values = evaluate('mgga_x_ofr2', spin, rho, sigma=sigma, lapl=lapl,
                          tau=tau, precision=precision, max_order=3, backend='jet')
        fields = {}
        for field in ['zk', 'vrho', 'vsigma', 'v2sigma2', 'v3rhosigma2', 'v3sigma3']:
            key = 'mgga_x_ofr2/'+spin_name+'/'+field
            fields[field] = {'reference': values[field],
                             'cpu': cpu[key][[0, 70]].tolist(),
                             'device': device[key][[0, 70]].tolist()}
        report['cases'].append({'spin': spin_name, 'rho': rho,
                                'precision': precision, 'fields': fields})
args.output.write_text(json.dumps(report, indent=2)+'\n')
print('Saved diagnostic reference; this does not authorize or mark a release PASS.')
