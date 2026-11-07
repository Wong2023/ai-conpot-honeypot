"""Synthetic finalizer checks: no official workbook or trained model is opened.

Run from the project root with:
    python -B -m pytest qualification/test_subnet_two_tank_v2_finalizer.py -q

The complete evidence fixture uses generated numerical recordings, dummy tensor
checkpoints, and mocked model loading/rollouts. Independent array audits still
run normally. Every created artifact lives in a temporary test directory.
"""

from contextlib import contextmanager, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np
import torch

from qualification import finalize_subnet_two_tank_v2 as finalizer


class FocusedFinalizerTests(unittest.TestCase):
    def test_stage_derivation_at_and_between_boundaries(self):
        stages = '500:50,1500:200,3500:600'
        self.assertEqual(finalizer.truncated_stages(stages, 2500),
                         '500:50,1500:200,2500:600')
        self.assertEqual(finalizer.truncated_stages(stages, 500), '500:50')
        self.assertEqual(finalizer.truncated_stages(stages, 250), '250:50')

    def test_invalid_stage_derivations_are_rejected(self):
        cases = [('500:50,500:60', 500), ('500:0', 500),
                 ('500:50', 501), ('500:50', True), ('', 10)]
        for stages, updates in cases:
            with self.subTest(stages=stages, updates=updates):
                with self.assertRaises(ValueError):
                    finalizer.truncated_stages(stages, updates)

    def test_history_and_accuracy_contract_cannot_be_relaxed(self):
        settings = finalizer.canonical(finalizer.asdict(finalizer.Settings()))
        self.assertEqual(finalizer._settings(settings).history, 100)
        for key, value in [('history', 200), ('maximum_full_nrmse', .31),
                           ('maximum_persistence_ratio', .81), ('dt', .2),
                           ('horizons', [200, 600])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                finalizer._settings({**settings, key: value})

    def test_checkpoint_parity_allows_only_rounding_difference(self):
        saved = {'indices': np.arange(2),
                 'predictions': np.array([[1., 2.]], dtype=np.float32)}
        reproduced = {key: value.copy() for key, value in saved.items()}
        self.assertTrue(finalizer._prediction_parity(saved, reproduced)['predictions']['exact'])
        reproduced['predictions'][0, 0] = np.nextafter(
            reproduced['predictions'][0, 0], np.float32(2))
        self.assertFalse(finalizer._prediction_parity(saved, reproduced)['predictions']['exact'])
        reproduced['predictions'][0, 0] += np.float32(.01)
        with self.assertRaisesRegex(ValueError, 'does not reproduce'):
            finalizer._prediction_parity(saved, reproduced)

    def test_checkpoint_parity_rejects_missing_truncated_and_nonfinite_evidence(self):
        saved = {'predictions': np.ones((2, 2), dtype=np.float32)}
        cases = [{}, {'predictions': np.ones((1, 2), dtype=np.float32)},
                 {'predictions': np.full((2, 2), np.nan, dtype=np.float32)}]
        for reproduced in cases:
            with self.subTest(keys=list(reproduced)), self.assertRaises(ValueError):
                finalizer._prediction_parity(saved, reproduced)

    def test_failed_selection_cannot_open_training(self):
        with tempfile.TemporaryDirectory() as temporary:
            selection = Path(temporary) / 'selection.json'
            selection.write_text(json.dumps({'schema_version': 1, 'passed': False}))
            with mock.patch.object(finalizer, 'read_training') as reader:
                with self.assertRaisesRegex(ValueError, 'Selection has not passed'):
                    finalizer.preflight(Path(temporary) / 'run', selection)
            reader.assert_not_called()

    def test_preflight_failure_records_attempt_without_testing_access_or_overwrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            output = base / 'new-output'
            with mock.patch.object(finalizer, 'preflight', side_effect=ValueError('synthetic failed gate')):
                with mock.patch.object(finalizer, 'read_recording') as reader:
                    with redirect_stdout(io.StringIO()):
                        report = finalizer.finalize(base / 'run', base / 'selection.json',
                                                    output, base / 'must-not-open.xlsx')
            reader.assert_not_called()
            self.assertFalse(report['official_test_opened'])
            self.assertFalse(report['passed'])
            self.assertEqual(report['status'], 'failed')
            self.assertTrue((output / 'started.json').exists())
            self.assertTrue((output / 'result.json').exists())
            with self.assertRaises(FileExistsError):
                finalizer.finalize('unused', 'unused', output, 'unused')

    def test_evidence_writes_are_exclusive_and_strict_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'result.json'
            finalizer.write_json_new(path, {'passed': False})
            with self.assertRaises(FileExistsError):
                finalizer.write_json_new(path, {'passed': True})
            self.assertFalse(json.loads(path.read_text())['passed'])
            bad = Path(temporary) / 'bad.json'
            with self.assertRaises(ValueError):
                finalizer.write_json_new(bad, {'number': float('nan')})
            self.assertFalse(bad.exists())
            archive = Path(temporary) / 'predictions.npz'
            finalizer.write_npz_new(archive, {'values': np.array([1.])})
            with self.assertRaises(FileExistsError):
                finalizer.write_npz_new(archive, {'values': np.array([2.])})
            np.testing.assert_array_equal(finalizer.read_npz(archive)['values'], [1.])

    def test_checkpoint_metadata_is_checked_after_its_hash_matches(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'dummy.pt'
            normalization = {'u_mean': [1.], 'u_std': [2.],
                             'y_mean': [3., 4.], 'y_std': [5., 6.]}
            settings = finalizer.canonical(finalizer.asdict(finalizer.Settings()))
            manifest = {'arguments': {'seed': 1}, 'normalization': normalization,
                        'settings': settings}
            checkpoint = {'state_dict': {'dummy': torch.zeros(1)}, 'seed': 0,
                          'normalization': normalization, 'settings': settings,
                          'manifest_sha256': 'synthetic-manifest-hash', 'update': 1000}
            torch.save(checkpoint, path)
            result = {'checkpoint_sha256': finalizer.sha256(path),
                      'manifest_sha256': checkpoint['manifest_sha256']}
            with self.assertRaisesRegex(ValueError, 'Checkpoint seed mismatch'):
                finalizer._checkpoint(path, manifest, result, 1000)


class SyntheticEvidence:
    """A complete, deliberately artificial selection and four training runs."""

    def __init__(self, base):
        self.base = Path(base)
        self.config = finalizer.Settings()
        self.settings = finalizer.canonical(finalizer.asdict(self.config))
        self.stages = '500:50,1500:200,3500:600'
        self.source = {'synthetic.py': '0' * 64}
        self.arguments = {'lr': .001, 'batch': 32, 'grad_norm': 10.,
                          'max_seconds': 7200, 'min_updates': 3000,
                          'val_interval': 250, 'patience': 12}
        time = np.arange(21000) * .1
        self.recording = {
            'time': time,
            'u': (50 + 20 * np.sin(time / 20))[:, None],
            'y': np.column_stack((4 + np.sin(time / 31), 6 + 2 * np.cos(time / 37))),
        }
        # This cannot be mistaken for a real workbook. Its reader is mocked.
        self.training = self.base / 'synthetic.xlsx'
        self.training.write_text('Synthetic test sentinel; not an Excel workbook')

    @staticmethod
    def predictions(commands, readings, config):
        arrays = {
            'full_indices': np.arange(config.history, len(readings), dtype=np.int64),
            'full_predictions': readings[config.history:].copy(),
            'full_latents': np.zeros((len(readings) - config.history + 1, config.nx),
                                    dtype=np.float32),
        }
        for horizon in config.horizons:
            origins = np.arange(config.history, len(readings) - horizon + 1,
                                config.rolling_stride)
            arrays[f'rolling_{horizon}_starts'] = origins
            arrays[f'rolling_{horizon}_predictions'] = readings[origins[:, None] + np.arange(horizon)]
        return arrays

    def write_run(self, index, best_update, stages):
        directory = self.base / ('full' if index == -1 else f'fold-{index}')
        directory.mkdir()
        if index == -1:
            fold = {'name': 'full-training-fixed-budget',
                    'fit_segments': [[0, 21000]], 'validation': None}
        else:
            fold = finalizer.canonical(finalizer.development_folds()[index].to_dict())
        normalization = finalizer.fit_normalization(self.recording, fold['fit_segments'])
        manifest = {
            'arguments': {**self.arguments, 'training': str(self.training), 'seed': 0,
                          'fold': index, 'stages': stages, 'history': 100},
            'settings': self.settings, 'sources': self.source,
            'training_sha256': finalizer.TRAINING_SHA256,
            'model_recipe': finalizer.model_recipe(self.config),
            'official_test_used': False, 'environment': {}, 'upstream': {},
            'fold': fold, 'normalization': {key: value.tolist() for key, value in normalization.items()},
        }
        finalizer.write_json_new(directory / 'manifest.json', manifest)
        torch.save({
            'state_dict': {'synthetic': torch.zeros(1)},
            'manifest_sha256': finalizer.sha256(directory / 'manifest.json'),
            'update': best_update, 'seed': 0, 'settings': self.settings,
            'normalization': manifest['normalization'],
        }, directory / 'best.pt')
        finalizer.write_json_new(directory / 'result.json', {
            'status': 'completed', 'stop_reason': 'max_updates',
            'manifest_sha256': finalizer.sha256(directory / 'manifest.json'),
            'checkpoint_sha256': finalizer.sha256(directory / 'best.pt'),
            'updates': best_update if index == -1 else 3500, 'best_update': best_update,
            'validation_score': None if index == -1 else 0.,
        })
        finalizer.write_npz_new(directory / 'fitting.npz', {
            **finalizer._fit_arrays(self.recording, fold['fit_segments']), **normalization,
        })
        if index != -1:
            validation = finalizer.slice_recording(self.recording, fold['validation'])
            validation = {**validation, 'source_time': validation['time'].copy(),
                          'time': np.arange(len(validation['u'])) * .1}
            finalizer.write_npz_new(directory / 'validation.npz', validation)
            finalizer.write_npz_new(directory / 'validation_predictions.npz',
                                   self.predictions(validation['u'], validation['y'], self.config))
            audit = finalizer.audit_saved_predictions(directory / 'fitting.npz',
                directory / 'validation.npz', directory / 'validation_predictions.npz',
                self.settings, finalizer.trace(self.config))
            producer = {key: audit[key] for key in ('metrics', 'gates', 'passed', 'validation_score')}
            finalizer.write_json_new(directory / 'validation_report.json', {
                **producer, 'update': best_update, 'score': 0., 'trace': finalizer.trace(self.config),
            })
        else:
            audit = None
        completed = best_update if index == -1 else 3500
        parsed_stages = finalizer.parse_stages(stages)
        rows = [{'event': 'started', 'parameters': 1}]
        for update in range(1, completed + 1):
            unroll = next(horizon for end, horizon in parsed_stages if update <= end)
            if update == 1 or any(update == end + 1 for end, horizon in parsed_stages[:-1]):
                rows.append({'event': 'stage', 'update': update, 'unroll': unroll})
            rows.append({'event': 'update', 'update': update, 'unroll': unroll,
                         'loss': .2, 'gradient_norm_before_clip': .3,
                         'elapsed_seconds': update / 1000})
            if index != -1 and (update % self.arguments['val_interval'] == 0 or update == completed):
                if update == best_update:
                    metrics, score, passed = audit['metrics'], 0., True
                else:
                    metrics = {'full': {'rmse': (.6 * normalization['y_std']).tolist(),
                                        'nrmse': [.6, .6]}}
                    for family in ('rolling_300', 'rolling_600'):
                        metrics[family] = {'rmse': [.4, .4], 'persistence_rmse': [1., 1.],
                                           'ratio': [.4, .4]}
                    score, passed = 2., False
                rows.append({'event': 'validation', 'update': update, 'metrics': metrics,
                             'score': score, 'passed': passed, 'elapsed_seconds': update / 1000})
        with (directory / 'training.jsonl').open('x', encoding='utf-8') as stream:
            for row in rows:
                stream.write(json.dumps(row, allow_nan=False) + '\n')
        return directory

    def build(self):
        self.cv = [self.write_run(index, update, self.stages)
                   for index, update in enumerate((500, 1000, 1500))]
        self.full = self.write_run(-1, 1000, '500:50,1000:200')
        self.selection = {
            'schema_version': 1, 'passed': True, 'official_test_used_for_selection': False,
            'selection_helper_sha256': finalizer.sha256(
                Path(finalizer.__file__).with_name('select_subnet_two_tank_v2.py')),
            'selected_seed': 0, 'settings': self.settings, 'sources': self.source,
            'training_sha256': finalizer.TRAINING_SHA256, 'fit_arguments': self.arguments,
            'development_stages': self.stages, 'stages': '500:50,1000:200',
            'fixed_updates': 1000, 'fixed_update_rule': 'median_selected_seed_cv_best_update',
            'cv_folds': [
                {'fold': index, 'run': str(directory),
                 'hashes': {name: finalizer.sha256(directory / name) for name in finalizer.CV_FILES}}
                for index, directory in enumerate(self.cv)
            ],
        }
        self.selection_path = self.base / 'selection.json'
        finalizer.write_json_new(self.selection_path, self.selection)


@contextmanager
def synthetic_evidence():
    with tempfile.TemporaryDirectory() as temporary:
        fixture = SyntheticEvidence(temporary)
        with (
            mock.patch.object(finalizer, 'sources', return_value=fixture.source),
            mock.patch.object(finalizer, 'environment', return_value={}),
            mock.patch.object(finalizer, 'verify_deepsi', return_value={}),
            mock.patch.object(finalizer, 'read_training', return_value=fixture.recording),
            mock.patch.object(finalizer, 'load_final_model', return_value=object()),
            mock.patch.object(finalizer, 'rollout', side_effect=(
                lambda model, commands, readings, config:
                fixture.predictions(commands, readings, config)
            )) as runner,
        ):
            fixture.build()
            fixture.runner = runner
            yield fixture


class EvidenceChainTests(unittest.TestCase):
    def test_complete_chain_and_tampering_block_testing(self):
        with synthetic_evidence() as fixture:
            result = finalizer.preflight(fixture.full, fixture.selection_path)
            proof = result[-1]
            self.assertTrue(proof['passed'])
            self.assertEqual(proof['fixed_updates'], 1000)
            self.assertEqual(len(proof['cv_folds']), 3)
            self.assertEqual(fixture.runner.call_count, 3)
            self.assertTrue(all(item['audit']['passed'] for item in proof['cv_folds']))
            self.assertTrue(all(item['checkpoint_prediction_parity']['full_predictions']['exact']
                                for item in proof['cv_folds']))
            with (fixture.cv[0] / 'validation_predictions.npz').open('ab') as stream:
                stream.write(b'Synthetic tampering')
            with mock.patch.object(finalizer, 'read_recording') as reader:
                with redirect_stdout(io.StringIO()):
                    report = finalizer.finalize(fixture.full, fixture.selection_path,
                        fixture.base / 'tampered-attempt', fixture.base / 'must-not-open.xlsx')
            reader.assert_not_called()
            self.assertFalse(report['official_test_opened'])
            self.assertFalse(report['preflight_passed'])
            self.assertFalse(report['passed'])
            self.assertIn('hash mismatch', report['failure'])
            self.assertTrue((fixture.base / 'tampered-attempt' / 'result.json').exists())

    def test_nonmedian_budget_blocks_test_even_when_all_cv_predictions_pass(self):
        with synthetic_evidence() as fixture:
            fixture.selection['fixed_updates'] = 1250
            fixture.selection_path.write_text(json.dumps(fixture.selection), encoding='utf-8')
            with mock.patch.object(finalizer, 'read_recording') as reader:
                with redirect_stdout(io.StringIO()):
                    report = finalizer.finalize(fixture.full, fixture.selection_path,
                        fixture.base / 'bad-median-attempt', fixture.base / 'must-not-open.xlsx')
            reader.assert_not_called()
            self.assertEqual(fixture.runner.call_count, 3)
            self.assertFalse(report['official_test_opened'])
            self.assertFalse(report['passed'])
            self.assertIn('not the CV median', report['failure'])
            self.assertTrue((fixture.base / 'bad-median-attempt' / 'started.json').exists())
            self.assertTrue((fixture.base / 'bad-median-attempt' / 'result.json').exists())

    def test_log_gap_blocks_testing_even_with_refreshed_selection_hash(self):
        with synthetic_evidence() as fixture:
            log = fixture.cv[0] / 'training.jsonl'
            lines = log.read_text(encoding='utf-8').splitlines()
            rows = [json.loads(line) for line in lines]
            rows = [row for row in rows if not (row['event'] == 'update' and row['update'] == 2)]
            log.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
            fixture.selection['cv_folds'][0]['hashes']['training.jsonl'] = finalizer.sha256(log)
            fixture.selection_path.write_text(json.dumps(fixture.selection), encoding='utf-8')
            with mock.patch.object(finalizer, 'read_recording') as reader:
                with redirect_stdout(io.StringIO()):
                    report = finalizer.finalize(fixture.full, fixture.selection_path,
                        fixture.base / 'log-gap-attempt', fixture.base / 'must-not-open.xlsx')
            reader.assert_not_called()
            self.assertFalse(report['official_test_opened'])
            self.assertFalse(report['passed'])
            self.assertIn('update sequence', report['failure'])


if __name__ == '__main__':
    unittest.main()
