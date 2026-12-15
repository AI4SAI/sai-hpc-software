import importlib.util
from pathlib import Path
import tempfile
import unittest

RECIPE = Path(__file__).resolve().parents[1] / 'deployment/abacus-3.11.0-beta15/verify_xc.py'
SPEC = importlib.util.spec_from_file_location('verify_xc', RECIPE)
VERIFY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFY)

# beta15 output format; small synthetic values for parser behavior only.
RUNNING = '''#SCF IS CONVERGED#
#TOTAL-FORCE (eV/Angstrom)#
-----------------
Atoms Force_x Force_y Force_z
As1 0.5 -1.5 -0.3
Ga1 -0.5 1.5 0.3
-----------------

#TOTAL-STRESS (kbar)#
-----------------
Stress_x Stress_y Stress_z
1.0 2.0 3.0
2.0 4.0 5.0
3.0 5.0 6.0
-----------------
#TOTAL-PRESSURE# 1.0
!FINAL_ETOT_IS -4800.0 eV
'''


class XCQualificationTests(unittest.TestCase):
    def test_reads_scientific_values_from_running_log_not_stdout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'OUT.autotest').mkdir()
            running = root / 'OUT.autotest/running_scf.log'
            running.write_text(RUNNING)
            (root / 'abacus.log').write_text('LIBXC_AUDIT host_calls=10 device_calls=2 device_points=2048 library=/opt/libxc/lib/libxc.so.15\n')
            data = VERIFY.result(root)
            self.assertEqual(data['energy_ev'], -4800.0)
            self.assertEqual(len(data['forces_ev_angstrom']), 6)
            self.assertEqual(len(data['stress_kbar']), 9)
            self.assertEqual(data['audit'][0]['device_calls'], 2)
            for bad in (RUNNING.replace('#SCF IS CONVERGED#', '#SCF NOT CONVERGED#'),
                        RUNNING.replace('Ga1 -0.5 1.5 0.3', 'Ga1 1e999 1.5 0.3'),
                        RUNNING.replace('3.0 5.0 6.0', 'missing')):
                running.write_text(bad)
                with self.assertRaises(ValueError):
                    VERIFY.result(root)


if __name__ == '__main__':
    unittest.main()
