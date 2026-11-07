"""Export contract tests use synthetic networks only, never plant checkpoints."""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from torch import nn

from qualification import export_subnet_two_tank_v2 as exporter


class ToyEncoder(nn.Module):
    def forward(self, past_commands, past_readings):
        return past_readings[:, -1] + torch.cat((past_commands[:, -1], past_commands[:, -1]), dim=1) * .01


class ToyTransition(nn.Module):
    def forward(self, state, command):
        return state + torch.cat((command, command * 2), dim=1) * .1


class ToyModel(nn.Module):
    def __init__(self):
        super().__init__()
        self.encoder = ToyEncoder()
        self.f = ToyTransition()
        self.h = nn.Identity()


@pytest.fixture
def toy(tmp_path):
    model = ToyModel().eval()
    config = SimpleNamespace(history=3, nx=2, horizons=(3, 5), rolling_stride=2)
    data = {'u': np.arange(12, dtype=np.float64)[:, None],
            'y': np.arange(24, dtype=np.float64).reshape(12, 2)}
    exporter.export_networks(model, data, config, tmp_path)
    encoder, step = exporter.sessions(tmp_path)
    return model, config, data, encoder, step


def test_fixed_tolerances_distinguish_local_from_accumulated_parity():
    with pytest.raises(ValueError, match='parity failed'):
        exporter.parity(np.array([1.1e-5]), np.zeros(1), 'local')
    assert exporter.parity(np.array([1.1e-5]), np.zeros(1), 'accumulated', accumulated=True) > 0
    with pytest.raises(ValueError, match='indices differ'):
        exporter.parity(np.array([1]), np.array([2]), 'index', accumulated=True)
    with pytest.raises(ValueError, match='nonfinite'):
        exporter.parity(np.array([np.nan]), np.array([0.]), 'bad')


def test_actual_onnx_encoder_step_and_all_rolling_forecasts_are_regenerated(toy, tmp_path):
    model, config, data, encoder, step = toy
    arrays, stats = exporter.test_predictions(encoder, step, model, data, config, tmp_path)
    upast, ypast = data['u'][:3], data['y'][:3]
    state = ypast[-1] + upast[-1, 0] * .01
    expected = []
    for command in data['u'][3:, 0]:
        expected.append(state.copy())
        state = state + np.array([command, command * 2]) * .1
    np.testing.assert_allclose(arrays['full_predictions'], expected, atol=1e-5)
    np.testing.assert_allclose(arrays['full_latents'][-1], state, atol=1e-5)
    assert stats['full']['steps'] == 9
    for horizon in (3, 5):
        origins = np.arange(3, 12-horizon+1, 2)
        np.testing.assert_array_equal(arrays[f'rolling_{horizon}_starts'], origins)
        assert arrays[f'rolling_{horizon}_predictions'].shape == (len(origins), horizon, 2)
        anchors = data['y'][origins-1] + data['u'][origins-1] * .01
        np.testing.assert_allclose(arrays[f'rolling_{horizon}_predictions'][:, 0], anchors, atol=1e-5)


def test_same_input_step_corruption_fails_and_retains_partial_arrays(toy, tmp_path):
    model, config, data, encoder, step = toy
    class CorruptStep:
        def run(self, outputs, values):
            state, readings = step.run(outputs, values)
            return state + 1., readings
    partial = tmp_path / 'partial.npz'
    with pytest.raises(ValueError, match='Step state: numerical parity failed'):
        exporter.episode(encoder, CorruptStep(), model, data['u'][:3], data['y'][:3], data['u'][3:5],
                         partial_path=partial)
    with np.load(partial, allow_pickle=False) as saved:
        assert saved['predictions'].shape == (1, 2)
        assert saved['latents'].shape == (2, 2)


def test_final_advanced_state_must_be_finite(toy, tmp_path):
    model, config, data, encoder, step = toy
    class NonfiniteStep:
        def run(self, outputs, values):
            state, readings = step.run(outputs, values)
            state[:] = np.nan
            return state, readings
    with pytest.raises(ValueError, match='Step state: nonfinite'):
        exporter.episode(encoder, NonfiniteStep(), model, data['u'][:3], data['y'][:3], data['u'][3:4])


def test_failed_preflight_never_exports_and_retains_failure(monkeypatch, tmp_path):
    def refused(*args):
        raise ValueError('Unqualified candidate')
    def export_forbidden(*args):
        pytest.fail('Export called before qualification')
    monkeypatch.setattr(exporter.finalizer, 'preflight', refused)
    monkeypatch.setattr(exporter, 'export_networks', export_forbidden)
    destination = tmp_path / 'failed-attempt'
    report = exporter.export_qualified(tmp_path/'run', tmp_path/'selection.json', tmp_path/'qualification', destination)
    assert report['passed'] is False and report['status'] == 'failed'
    assert 'Unqualified candidate' in report['failure']
    assert (destination/'started.json').is_file() and (destination/'result.json').is_file()
    assert not (destination/'bundle.json').exists()
    with pytest.raises(FileExistsError):
        exporter.export_qualified(tmp_path/'run', tmp_path/'selection.json', tmp_path/'qualification', destination)


def test_failed_final_accuracy_flag_blocks_before_any_prediction_loading(tmp_path):
    exporter.write_json_new(tmp_path/'result.json', {'status':'completed','passed':False})
    with pytest.raises(ValueError, match='did not pass passed'):
        exporter.qualification_gate(tmp_path, Path('run'), Path('selection'), None, None, None, None, None)


def test_accumulated_parity_checks_all_arrays_and_rejects_missing_rolling_rows():
    actual = {'full_predictions': np.ones((2, 2)), 'rolling_300_starts':np.array([100])}
    expected = {key:value.copy() for key,value in actual.items()}
    assert set(exporter.compare_arrays(actual, expected)) == set(actual)
    expected['rolling_300_starts'] = np.array([101])
    with pytest.raises(ValueError, match='indices differ'):
        exporter.compare_arrays(actual, expected)
    with pytest.raises(ValueError, match='array keys differ'):
        exporter.compare_arrays({}, expected)


def test_optional_microbenchmark_records_every_call_and_scope():
    class CountStep:
        def __init__(self):
            self.calls = 0
        def run(self, outputs, values):
            self.calls += 1
            return values['state'], values['state']
    step = CountStep()
    values, report = exporter.benchmark(step, np.zeros(2), np.array([[0.], [100.]]))
    assert step.calls == exporter.BENCHMARK_CALLS + exporter.BENCHMARK_WARMUP
    assert values.shape == (10000,)
    assert report['p99_ms'] == np.percentile(values, 99)
    assert report['passed'] == (report['p99_ms'] < 50.)
    assert 'no Llama' in report['scope'] and 'GPU claim' in report['scope']
