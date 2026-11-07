"""Synthetic integrity tests for audit semantics; these are not boiler tests."""
import argparse
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

import audit_csv as audit


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.directory = Path(self.temp.name)
        self.args = argparse.Namespace(start_time=0.0, stop_time=4.0,
            time_tolerance=1e-7, control_atol=1e-7, schedule=None,
            allow_different_inputs=False)
        self.policy = {"convergence_max_absolute_error": {"T_S": .02, "p_S": .02, "qm_S": .05, "V_l": .002}}
        self.constants = audit.source_constants()

    def tearDown(self):
        self.temp.cleanup()

    def frame(self, times=None):
        times = np.arange(5, dtype=float) if times is None else np.array(times, dtype=float)
        n = len(times)
        return pd.DataFrame({"time": times, "q_F": 400 * times / 3600,
            "Y_Valve": times / 900, "T_S": np.full(n,100.),
            "p_S": np.ones(n), "qm_S": np.zeros(n), "V_l": np.full(n,67.),
            "controller.x": np.zeros(n), "controller.y": np.zeros(n),
            "limiter.y": np.zeros(n)})

    def write(self, frame, name="sample.csv"):
        path = self.directory / name
        frame.to_csv(path,index=False)
        return path

    def test_complete_finite_schema_passes_only_csv_checks(self):
        r = audit.audit(self.write(self.frame()), self.args, self.policy, self.constants)
        self.assertEqual(r["status"], "CSV_CHECKS_PASS")
        self.assertTrue(r["not_checked"])

    def test_missing_second_fails_even_if_final_time_present(self):
        r = audit.audit(self.write(self.frame([0,1,3,4])), self.args,self.policy,self.constants)
        self.assertEqual(r["status"],"FAIL")
        self.assertTrue(any("Missing 1 integer" in e for e in r["errors"]))

    def test_premature_final_time_fails(self):
        r=audit.audit(self.write(self.frame([0,1,2,3])),self.args,self.policy,self.constants)
        self.assertEqual(r["status"],"FAIL")
        self.assertTrue(any("finish" in e for e in r["errors"]))

    def test_nonfinite_optional_column_fails(self):
        f=self.frame(); f["extra"]=0.; f.loc[2,"extra"]=np.inf
        r=audit.audit(self.write(f),self.args,self.policy,self.constants)
        self.assertEqual(r["status"],"FAIL")
        self.assertEqual(r["nonfinite_by_column"]["extra"],1)

    def test_pre_event_invalid_domain_is_not_hidden(self):
        f=self.frame([0,1,2,2,3,4]); f.loc[2,"V_l"]=-1
        r=audit.audit(self.write(f),self.args,self.policy,self.constants)
        self.assertEqual(r["domain_violations_raw_rows"]["liquid_volume_outside_open_interval"],1)
        self.assertEqual(r["status"],"FAIL")

    def test_grid_uses_last_event_row_and_never_interpolates(self):
        f=self.frame([0,1,2,2,3,4]); f.loc[2,"p_S"]=2.; f.loc[3,"p_S"]=3.
        g,info=audit.post_event_grid(f,0,4,1e-7)
        self.assertEqual(g.loc[2,"p_S"],3.)
        self.assertEqual(info["duplicate_integer_rows_resolved_last"],1)

    def test_observed_shifted_event_needs_explicit_microsecond_alignment(self):
        # Actual nominal event timing: solver emits a before/after pair just
        # beyond the old 1e-7 grid tolerance. No raw timestamp is rewritten.
        shifted = 12600.00000012605
        f = self.frame([12599,12600,shifted,shifted,12601])
        f["Y_Valve"] = [.9,.9,.9,1.,1.]
        f["qm_S"] = [160.,160.,160.,178.,178.]
        strict, _ = audit.post_event_grid(f,12599,12601,1e-7)
        aligned, _ = audit.post_event_grid(f,12599,12601,1e-6)
        self.assertEqual(strict.loc[12600,"Y_Valve"],.9)
        self.assertEqual(strict.loc[12600,"qm_S"],160.)
        self.assertEqual(aligned.loc[12600,"Y_Valve"],1.)
        self.assertEqual(aligned.loc[12600,"qm_S"],178.)
        self.assertEqual(aligned.loc[12600,"time"],shifted)

    def test_decreasing_raw_time_is_error(self):
        with self.assertRaisesRegex(ValueError,"decrease"):
            audit.post_event_grid(self.frame([0,2,1,3,4]),0,4,1e-7)

    def test_composition_suffix_aliases(self):
        f=self.frame().rename(columns={n:"plant."+n for n in audit.DIAGNOSTICS})
        r=audit.audit(self.write(f),self.args,self.policy,self.constants)
        self.assertEqual(r["status"],"CSV_CHECKS_PASS")

    def test_stock_aliases_avoid_watt_heat_alias(self):
        f=self.frame().rename(columns={"q_F":"q_F_Tab.y","Y_Valve":"Y_Valve_Tab.y"})
        f["evaporator.q_F"]=f["q_F_Tab.y"]*1e6
        self.assertEqual(audit.resolve(f,"q_F"),"q_F_Tab.y")
        r=audit.audit(self.write(f),self.args,self.policy,self.constants)
        self.assertEqual(r["status"],"CSV_CHECKS_PASS")
        with self.assertRaisesRegex(ValueError,"Missing"):
            audit.resolve(f.drop(columns=["q_F_Tab.y"]),"q_F")

    def test_schedule_switch_is_right_continuous(self):
        table=self.directory/"controls.txt"
        table.write_text("#1\ndouble controls(2,3)\n5400 320 .8\n5402 360 .9\n")
        times=np.array([5399.,5400.,5401.,5402.])
        expected=audit.prescribed_controls(times,audit.read_schedule(table))
        self.assertEqual(expected["q_F"].tolist(),[400,320,320,360])
        self.assertEqual(expected["Y_Valve"].tolist(),[1,.8,.8,.9])

    def test_mismatched_schedule_fails(self):
        self.args.start_time=5400.; self.args.stop_time=5404.
        table=self.directory/"controls.txt"; table.write_text("#1\ndouble controls(1,3)\n5400 320 .8\n")
        self.args.schedule=table
        f=self.frame(np.arange(5400,5405)); f["q_F"]=400.; f["Y_Valve"]=1.
        r=audit.audit(self.write(f),self.args,self.policy,self.constants)
        self.assertEqual(r["status"],"FAIL")
        self.assertEqual(r["schedule_max_errors"]["q_F"],80.)

    def test_compare_threshold_and_matched_controls(self):
        first=self.write(self.frame(),"a.csv")
        f=self.frame(); f["p_S"]+=.021
        second=self.write(f,"b.csv")
        r=audit.compare([first,second],self.args,self.policy)
        self.assertEqual(r["status"],"FAIL")
        f=self.frame(); f["q_F"]+=1.; second=self.write(f,"b.csv")
        r=audit.compare([first,second],self.args,self.policy)
        self.assertTrue(any("matched-input" in e for e in r["errors"]))


if __name__=="__main__":
    unittest.main(verbosity=2)
