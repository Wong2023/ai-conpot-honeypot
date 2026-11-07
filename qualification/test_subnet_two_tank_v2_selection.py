"""Synthetic training-log provenance tests; no training or dataset access."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from qualification import select_subnet_two_tank_v2 as selector
from qualification import finalize_subnet_two_tank_v2 as finalizer


def synthetic_metrics(score):
    metrics = {'full': {'nrmse': [.30 * score, .30 * score],
                        'rmse': [.60 * score, 1.20 * score]}}
    for family in ('rolling_300', 'rolling_600'):
        metrics[family] = {'rmse': [.80 * score, .80 * score],
                           'persistence_rmse': [1., 1.], 'ratio': [.80 * score, .80 * score]}
    return metrics


class TrainingLogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'training.jsonl'
        self.manifest = {'arguments': {'stages': '2:1,6:2', 'val_interval': 2},
                         'fold': {'validation': [0, 1000]},
                         'normalization': {'y_std': [2., 4.]}}
        self.result = {'status': 'completed', 'stop_reason': 'max_updates',
                       'updates': 6, 'best_update': 4, 'validation_score': .5}
        self.report = {'update': 4, 'score': .5, 'validation_score': .15,
                       'metrics': synthetic_metrics(.5)}
        self.audit = {'validation_score': .15, 'metrics': synthetic_metrics(.5)}
        self.rows = [{'event': 'started', 'parameters': 1}]
        for update in range(1, 7):
            unroll = 1 if update <= 2 else 2
            if update in (1, 3):
                self.rows.append({'event': 'stage', 'update': update, 'unroll': unroll})
            self.rows.append({'event': 'update', 'update': update, 'unroll': unroll,
                              'loss': .1, 'gradient_norm_before_clip': .2,
                              'elapsed_seconds': update})
            if update % 2 == 0:
                score = {2: 2., 4: .5, 6: 1.}[update]
                self.rows.append({'event': 'validation', 'update': update, 'score': score,
                                  'metrics': synthetic_metrics(score), 'passed': score <= 1.,
                                  'elapsed_seconds': update})

    def verify(self):
        self.path.write_text(''.join(json.dumps(row) + '\n' for row in self.rows), encoding='utf-8')
        return selector.verify_training_log(self.path, self.manifest, self.result,
                                            self.report, self.audit)

    def test_complete_log_finds_strict_minimum_and_hash(self):
        result = self.verify()
        self.assertTrue(result['passed'])
        self.assertEqual(result['best_update'], 4)
        self.assertEqual(result['best_worst_gate_score'], .5)
        self.assertEqual(result['validation_updates'], [2, 4, 6])
        self.assertEqual(result['training_sha256'], selector.sha256(self.path))
        self.assertIn('training.jsonl', selector.HASH_FILES)
        self.assertIn('training.jsonl', finalizer.CV_FILES)

    def test_tampered_best_checkpoint_is_rejected(self):
        self.result.update(best_update=6, validation_score=1.)
        self.report.update(update=6, score=1., validation_score=.3, metrics=synthetic_metrics(1.))
        self.audit.update(validation_score=.3, metrics=synthetic_metrics(1.))
        with self.assertRaisesRegex(ValueError, 'earliest strict log minimum'):
            self.verify()

    def test_equal_score_keeps_earliest_checkpoint(self):
        last = next(row for row in self.rows if row['event'] == 'validation' and row['update'] == 6)
        last.update(score=.5, metrics=synthetic_metrics(.5))
        self.assertEqual(self.verify()['best_update'], 4)
        self.result['best_update'] = 6
        self.report['update'] = 6
        with self.assertRaisesRegex(ValueError, 'earliest strict log minimum'):
            self.verify()

    def test_missing_update_is_rejected(self):
        self.rows = [row for row in self.rows
                     if not (row['event'] == 'update' and row['update'] == 3)]
        with self.assertRaisesRegex(ValueError, 'update sequence'):
            self.verify()

    def test_duplicate_update_is_rejected(self):
        index = next(i for i, row in enumerate(self.rows)
                     if row['event'] == 'update' and row['update'] == 3)
        self.rows.insert(index + 1, deepcopy(self.rows[index]))
        with self.assertRaisesRegex(ValueError, 'update sequence'):
            self.verify()

    def test_missing_scheduled_validation_is_rejected(self):
        self.rows = [row for row in self.rows
                     if not (row['event'] == 'validation' and row['update'] == 6)]
        with self.assertRaisesRegex(ValueError, 'validation coverage'):
            self.verify()

    def test_nonfinite_training_loss_and_gradient_are_rejected(self):
        row = next(row for row in self.rows if row['event'] == 'update')
        for key in ('loss', 'gradient_norm_before_clip'):
            original = row[key]
            for value in (float('nan'), float('inf'), -1.):
                with self.subTest(key=key, value=value):
                    row[key] = value
                    with self.assertRaises(ValueError):
                        self.verify()
            row[key] = original

    def test_logged_score_cannot_disagree_with_its_metrics(self):
        first = next(row for row in self.rows if row['event'] == 'validation')
        first['score'] = .1
        with self.assertRaisesRegex(ValueError, 'Logged worst-gate score'):
            self.verify()

    def test_result_report_and_independent_audit_must_agree(self):
        cases = [('result', 'validation_score', .6), ('report', 'score', .6),
                 ('report', 'validation_score', .2), ('audit', 'validation_score', .2)]
        for target, key, value in cases:
            container = getattr(self, target)
            original = container[key]
            with self.subTest(target=target, key=key):
                container[key] = value
                with self.assertRaises(ValueError):
                    self.verify()
            container[key] = original
        self.audit['metrics'] = synthetic_metrics(.6)
        with self.assertRaisesRegex(ValueError, 'Independent audit worst-gate score'):
            self.verify()

    def test_full_fit_has_complete_updates_and_no_validation(self):
        self.manifest['fold']['validation'] = None
        self.result.update(best_update=6, validation_score=None)
        self.rows = [row for row in self.rows if row['event'] != 'validation']
        self.path.write_text(''.join(json.dumps(row) + '\n' for row in self.rows), encoding='utf-8')
        proof = selector.verify_training_log(self.path, self.manifest, self.result)
        self.assertTrue(proof['passed'])
        self.assertEqual(proof['best_update'], 6)
        self.assertEqual(proof['validation_updates'], [])
        self.result['best_update'] = 5
        with self.assertRaisesRegex(ValueError, 'fixed|Fixed'):
            selector.verify_training_log(self.path, self.manifest, self.result)

    def test_truncated_log_and_failed_event_are_rejected(self):
        self.verify()
        self.path.write_text(self.path.read_text(encoding='utf-8').rstrip('\n'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Truncated'):
            selector.verify_training_log(self.path, self.manifest, self.result, self.report, self.audit)
        self.rows.append({'event': 'failed', 'reason': 'synthetic failure'})
        with self.assertRaisesRegex(ValueError, 'Unexpected or failed'):
            self.verify()


if __name__ == '__main__':
    unittest.main()
