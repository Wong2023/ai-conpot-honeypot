"""Synthetic tests of evidence semantics; no HAI CSV or model is opened."""
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from qualification.hai_p1 import audit
from qualification.hai_p1.manifest import FIELDS, COMMANDS, ANALOG_COMMANDS, BOOLEAN_COMMANDS


class EvidenceSemanticsTests(unittest.TestCase):
    def test_jitter_accumulates_against_last_anchor(self):
        values = np.array([0., 1., 2., 3., 4., 5., 4., 3., 2., 1., 0.])
        events = audit.meaningful_events(values, np.arange(len(values)), np.ones(len(values),bool), 5)
        self.assertEqual(events, [(5, 0., 1), (10, 5., -1)])

    def test_subthreshold_jitter_is_not_switching(self):
        values = np.array([50., 50.01, 49.99, 50.02, 50.])
        self.assertEqual(audit.meaningful_events(values, np.arange(5), np.ones(5,bool),5), [])

    def test_gap_resets_threshold_anchor(self):
        values = np.array([0., 4., 10., 15.])
        events = audit.meaningful_events(values,np.array([0,1,9,10]),np.ones(4,bool),5)
        self.assertEqual(events,[(3,10.,1)])

    def test_invalid_resets_anchor_and_is_not_a_boolean(self):
        field = BOOLEAN_COMMANDS[0]
        values = np.array([0., 524320., 1., 0.])
        valid = audit.field_valid(values,field)
        self.assertEqual(valid.tolist(),[True,False,True,True])
        self.assertEqual(audit.meaningful_events(values,np.arange(4),valid,1),[(3,1.,-1)])

    def test_context_includes_endpoint_and_detects_gap(self):
        times = np.arange(361)
        valid = np.ones(361,bool)
        self.assertEqual(np.flatnonzero(audit.context_valid(times,valid)).tolist(),[180])
        valid[360] = False
        self.assertFalse(audit.context_valid(times,valid).any())
        times[200:] += 1
        self.assertFalse(audit.context_valid(times,np.ones(361,bool)).any())

    def test_context_ignores_break_outside_window(self):
        times = np.arange(800)
        times[400:] += 10
        good = audit.context_valid(times,np.ones(800,bool))
        self.assertTrue(good[180])
        self.assertTrue(good[580])
        self.assertFalse(good[400])

    def test_constant_runs_split_at_gaps_changes_and_invalid(self):
        values = np.array([1.,1.,1.,1.,2.,2.,2.,2.])
        times = np.array([0,1,4,5,6,7,8,9])
        valid = np.array([True,True,True,True,True,False,True,True])
        self.assertEqual(audit.constant_run_durations(values,times,valid).tolist(),[1,1,0,1])

    def test_dwell_inclusive_sixtieth_second(self):
        values = np.zeros(62)
        values[60] = 1.01
        self.assertFalse(audit.sustained(values,0,np.ones(62,bool),1,60))
        values[60] = 1
        self.assertTrue(audit.sustained(values,0,np.ones(62,bool),1,60))
        self.assertFalse(audit.sustained(values,2,np.ones(62,bool),1,60))

    def test_exact_hold_uses_declared_precision(self):
        field = ANALOG_COMMANDS[0]
        x = np.zeros(400)
        x[200] = .004
        eligible = audit.context_valid(np.arange(400),np.ones(400,bool))
        exact, approx = audit.held_masks({field.tag:x},[field],eligible,{'percent':1})
        self.assertTrue(exact[180])
        x[200] = .006
        exact, approx = audit.held_masks({field.tag:x},[field],eligible,{'percent':1})
        self.assertFalse(exact[180])
        self.assertTrue(approx[180])
        x[200] = 1.01
        exact, approx = audit.held_masks({field.tag:x},[field],eligible,{'percent':1})
        self.assertFalse(approx[180])

    def test_halfway_values_share_decimal_quantizer_everywhere(self):
        field = ANALOG_COMMANDS[0]
        self.assertEqual(audit.quantize(np.array([.235,1.225,-.235]),.01).tolist(),[.24,1.23,-.24])
        x=np.full(400,.235)
        x[200]=.24
        eligible=audit.context_valid(np.arange(400),np.ones(400,bool))
        exact,_=audit.held_masks({field.tag:x},[field],eligible,{'percent':1})
        self.assertTrue(exact[180])

    def test_nonoverlap_includes_history_and_future(self):
        mask = np.zeros(1100,bool)
        mask[180:920] = True
        self.assertEqual(audit.nonoverlap_indices(mask),[180,541,902])

    def test_join_uses_timestamp_not_row_number(self):
        report = audit.paired_comparison(np.array([10,11,12]),np.array([1.,2.,3.]),
            np.array([12,10,13]),np.array([3.,1.,99.]),.01)
        self.assertEqual(report['joined_rows'],2)
        self.assertEqual(report['exact_equal_pairs'],2)
        self.assertEqual(report['canonical_only'],1)
        self.assertEqual(report['ordinary_only'],1)

    def test_duplicate_timestamp_join_refused(self):
        report = audit.paired_comparison(np.array([1,1]),np.array([0.,1.]),np.array([1]),np.array([0.]),.01)
        self.assertEqual(report['status'],'refused_duplicate_timestamps')

    def test_final_and_attack_values_refused_before_open(self):
        with self.assertRaises(ValueError):
            audit.scan_csv(Path('not_present/end-train4.csv'),[])
        with self.assertRaises(ValueError):
            audit.scan_csv(Path('not_present/end-test1.csv'),[])

    def test_unpadded_hour_across_midnight_is_continuous(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'end-train1.csv'
            path.write_text('time,A\n2022-08-04 23:59:59,0\n2022-08-05 0:00:00,1\n2022-08-05 0:00:01,2\n')
            times,values,report = audit.scan_csv(path,['A'])
            self.assertEqual(report['invalid_timestamps'],0)
            self.assertEqual(report['cadence_counts'],{'1':2})

    def test_csv_quality_preserves_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'end-train1.csv'
            path.write_text('time,A,B\n2022-01-01 00:00:00,0,524320\n2022-01-01 00:00:01,bad,\n2022-01-01 00:00:03,inf,1\n')
            times,values,report = audit.scan_csv(path,['A','B'])
            self.assertEqual(report['gaps_over_1s'],1)
            self.assertEqual(report['column_quality']['A']['nonnumeric'],1)
            self.assertEqual(report['column_quality']['A']['nonfinite_nonmissing'],2)
            self.assertEqual(report['column_quality']['B']['missing'],1)
            self.assertEqual(report['column_quality']['B']['value_524320_count'],1)
            self.assertEqual(values['B'][0],524320)
            self.assertTrue(np.isnan(values['A'][1]))

    def test_full_recording_audit_with_synthetic_paired_sources(self):
        policy = json.loads(Path(audit.__file__).with_name('readiness-policy.json').read_text(encoding='utf-8-sig'))
        n = 800
        fields = {f.tag: np.full(n, max(0., f.minimum)) for f in FIELDS}
        fields[COMMANDS[0].tag][250:550] = 7.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for directory, filename, columns in (
                ('haiend-23.05','end-train1.csv',fields),
                ('hai-23.05','hai-train1.csv',{alias:fields[tag] for tag,alias in audit.CROSSCHECK_ALIASES.items()})):
                (root/directory).mkdir()
                with (root/directory/filename).open('w',newline='') as stream:
                    writer=csv.writer(stream)
                    writer.writerow(['time',*columns])
                    for i in range(n):
                        writer.writerow([str(np.datetime64('2022-01-01T00:00:00')+np.timedelta64(i,'s')),
                                         *(column[i] for column in columns.values())])
            evidence=io.StringIO()
            report=audit.audit_recording(1,root,policy,evidence)
            self.assertEqual(report['canonical_quality']['rows'],800)
            commands=report['commands'][COMMANDS[0].tag]
            self.assertEqual(commands['meaningful_up'],1)
            self.assertEqual(commands['meaningful_down'],1)
            self.assertEqual(commands['sustained_up'],1)
            self.assertEqual(commands['sustained_down'],1)
            events=[json.loads(line) for line in evidence.getvalue().splitlines()]
            self.assertEqual(len(events),2)
            self.assertIn('180',events[0]['sensor_deltas'])
            self.assertEqual(report['timestamp_crosschecks']['DM-TIT01 / P1_TIT01']['exact_equal_pairs'],800)

    def test_missing_auxiliary_context_keeps_evidence_and_fails_quality(self):
        policy = json.loads(Path(audit.__file__).with_name('readiness-policy.json').read_text(encoding='utf-8-sig'))
        n = 800
        fields = {f.tag: np.full(n, max(0., f.minimum)) for f in FIELDS if f.tag != 'DM-SW03-EM'}
        fields[COMMANDS[0].tag][250:550] = 7.
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for directory, filename, columns in (
                ('haiend-23.05','end-train1.csv',fields),
                ('hai-23.05','hai-train1.csv',{alias:fields[tag] for tag,alias in audit.CROSSCHECK_ALIASES.items()})):
                (root/directory).mkdir()
                with (root/directory/filename).open('w',newline='') as stream:
                    writer=csv.writer(stream)
                    writer.writerow(['time',*columns])
                    for i in range(n):
                        writer.writerow([str(np.datetime64('2022-01-01T00:00:00')+np.timedelta64(i,'s')),
                                         *(column[i] for column in columns.values())])
            evidence=io.StringIO()
            report=audit.audit_recording(1,root,policy,evidence)
            events=[json.loads(line) for line in evidence.getvalue().splitlines()]
            self.assertEqual(len(events),2)
            self.assertTrue(all(event['qualifies'] for event in events))
            self.assertIsNone(events[0]['context_values']['DM-SW03-EM'])
            self.assertIn('DM-SW03-EM',events[0]['invalid_context_fields'])
            result=audit.evaluate([dict(report,recording=i) for i in (1,2,3)],policy)
            self.assertEqual(result['decision'],'FAIL')
            self.assertEqual(result['field_assignments']['DM-SW03-EM']['status'],'unresolved')
            self.assertTrue(any(f['kind']=='canonical_field_quality' and f['tag']=='DM-SW03-EM'
                                for f in result['failures']))

    def test_constant_required_controls_fail_even_if_fixed_classification(self):
        policy = json.loads(Path(audit.__file__).with_name('readiness-policy.json').read_text(encoding='utf-8-sig'))
        records=[]
        for number in (1,2,3):
            records.append({'recording':number,'commands':{f.tag:{'meaningful_up':0,'meaningful_down':0,
                'sustained_up':0,'sustained_down':0} for f in COMMANDS},
                'held_commands':{'exact':{'nonoverlapping_windows':100}},
                'canonical_quality':{k:0 for k in ('invalid_timestamps','duplicate_timestamps','nonincreasing_intervals','gaps_over_1s')},
                'fields':{f.tag:{'invalid_rows':0,'present':True,'observed':{'minimum':0.,'maximum':0.}} for f in FIELDS}})
        result=audit.evaluate(records,policy)
        self.assertEqual(result['decision'],'FAIL')
        self.assertEqual(len([f for f in result['failures'] if f['kind']=='command_coverage']),32)
        self.assertEqual(len(result['field_assignments']),50)
        self.assertEqual(result['field_assignments'][COMMANDS[0].tag]['status'],'fixed_operating_condition')


if __name__ == '__main__':
    unittest.main()
