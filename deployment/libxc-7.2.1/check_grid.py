"""Qualify common functionals, or run the separate non-release OFR2 diagnostic."""
import argparse
import json
import pathlib
import numpy as np
import pylibxc
from pylibxc import flags

p = argparse.ArgumentParser()
p.add_argument('mode', choices=['cpu', 'host', 'device'])
p.add_argument('output')
p.add_argument('--reference')
p.add_argument('--suite', choices=['common', 'ofr2-diagnostic'], default='common',
               help='OFR2 is a separate upstream numerical diagnostic, not a deployment gate')
args = p.parse_args()
if args.mode == 'device':
    import cupy as cp
    cp.cuda.runtime.getDeviceCount()
    flag = flags.XC_FLAGS_ON_DEVICE
else:
    flag = flags.XC_FLAGS_ON_HOST

names = ['lda_x', 'lda_c_vwn', 'lda_c_vwn_rpa', 'lda_c_pw', 'gga_x_pbe',
         'gga_c_pbe', 'hyb_gga_xc_hse06', 'hyb_gga_xc_lc_wpbe',
         'mgga_x_scan', 'mgga_c_scan', 'mgga_x_tpss', 'mgga_c_tpss']
if args.suite == 'ofr2-diagnostic':
    names = ['mgga_x_ofr2', 'mgga_c_ofr2']
data = {}
rows = []
for name in names:
    for spin in ['unpolarized', 'polarized']:
        # Include exact zeta 0,+/-1/2 and near-empty spin channels.
        density = np.repeat(np.logspace(-8, 1, 11), 7)
        zeta = np.tile(np.array([0., .5, -.5, .15, -.15, .999, -.999]), 11)
        if spin == 'polarized':
            rho = np.column_stack((density*(1+zeta)/2, density*(1-zeta)/2))
            sigma = np.column_stack((.02*rho[:, 0]**(8/3), np.zeros(len(rho)),
                                     .02*rho[:, 1]**(8/3)))
        else:
            rho = density[:, None]
            sigma = .02*rho**(8/3)
        sigma[::7] = 0.
        inp = {'rho': np.ascontiguousarray(rho), 'sigma': np.ascontiguousarray(sigma),
               'lapl': np.zeros_like(rho), 'tau': 2.5*rho**(5/3)}
        f = pylibxc.LibXCFunctional(name, spin, func_flags=flag)
        if args.mode == 'device':
            inp = {key: cp.asarray(value) for key, value in inp.items()}
        out = f.compute(inp, do_fxc=True,
                        do_kxc=bool(f.get_flags() & flags.XC_FLAGS_HAVE_KXC),
                        do_lxc=bool(f.get_flags() & flags.XC_FLAGS_HAVE_LXC))
        for field, value in out.items():
            arr = cp.asnumpy(value) if args.mode == 'device' else np.asarray(value)
            if not np.isfinite(arr).all():
                raise RuntimeError(f'nonfinite {name}/{spin}/{field}')
            data[f'{name}/{spin}/{field}'] = arr
        rows.append({'functional': name, 'spin': spin, 'fields': len(out), 'points': len(density)})
np.savez(args.output, **data)
report = {'mode': args.mode, 'suite': args.suite,
          'deployment_gate': args.suite == 'common',
          'cases': rows, 'arrays': len(data),
          'mapped_libxc': [s for s in pathlib.Path('/proc/self/maps').read_text().splitlines()
                           if 'libxc.so' in s]}
if args.reference:
    refs = np.load(args.reference)
    assert set(refs.files) == set(data)
    worst = (0., '')
    failures = []
    for key, arr in data.items():
        ref = refs[key]
        # Upstream fourth-order reference tolerance is 1e-8; keep a small absolute floor.
        tolerance = 1e-11 + 1e-8*np.abs(ref)
        ratio = float(np.max(np.abs(arr-ref)/tolerance))
        if ratio > worst[0]:
            worst = ratio, key
        if ratio > 1:
            index = np.unravel_index(np.argmax(np.abs(arr-ref)/tolerance), arr.shape)
            failures.append({'field': key, 'tolerance_ratio': ratio,
                             'failed_values': int(np.count_nonzero(np.abs(arr-ref)>tolerance)),
                             'worst_index': list(map(int,index)),
                             'reference': float(ref[index]), 'actual': float(arr[index])})
    report['worst_tolerance_ratio'], report['worst_field'] = worst
    report['failures'] = failures
    if failures:
        report['status'] = 'FAIL'
        pathlib.Path(args.output+'.json').write_text(json.dumps(report, indent=2)+'\n')
        raise RuntimeError(f'CPU reference mismatch: {len(failures)} fields; see {args.output}.json')
report['status'] = 'PASS'
pathlib.Path(args.output+'.json').write_text(json.dumps(report, indent=2)+'\n')
print(json.dumps({k: v for k,v in report.items() if k not in ['cases','mapped_libxc']}))
