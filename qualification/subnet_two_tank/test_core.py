"""Contract tests use small synthetic arrays, never fit a plant model."""

from dataclasses import replace

import numpy as np
import pytest
import torch
from openpyxl import Workbook
from torch import nn

from .config import Config
from .data import HEADERS, batch_windows, fit_normalization, read_recording, valid_origins
from .metrics import score_predictions
from .model import EncoderExport, StepExport, prediction_arrays, rollout_from_state, tensor
from .stability import command_cases, evaluate_stability


class TinyModel(nn.Module):
    """Transparent synthetic recurrence used only to test index contracts."""
    def encoder(self, upast, ypast):
        return ypast[:, -1].clone()

    def h(self, state):
        return state

    def f(self, state, command):
        return state + torch.cat([command, 2 * command], dim=1)


def small_config():
    return replace(Config(), history=2, horizons=(3, 5), rolling_stride=2, nx=2)


def small_data():
    return np.arange(12, dtype=np.float64)[:, None] / 10, np.arange(24, dtype=np.float64).reshape(12, 2)


def test_future_measurements_cannot_change_full_simulation():
    u, y = small_data()
    model, config = TinyModel(), small_config()
    before = prediction_arrays(model, u, y, config)
    changed = y.copy()
    changed[config.history:] += 10000
    after = prediction_arrays(model, u, changed, config)
    np.testing.assert_array_equal(before["full_predictions"], after["full_predictions"])
    np.testing.assert_array_equal(before["full_latents"], after["full_latents"])
    assert before["full_latents"].shape == (len(y) - config.history + 1, 2)


def test_current_command_changes_next_output_not_current_output():
    model = TinyModel()
    state = tensor([[1, 2]])
    commands = tensor([[[3], [0]]])
    predictions, latents = rollout_from_state(model, state, commands, keep_latents=True)
    np.testing.assert_array_equal(predictions, [[[1, 2], [4, 8]]])
    np.testing.assert_array_equal(latents, [[[1, 2], [4, 8], [4, 8]]])


def test_encoder_and_step_export_contract():
    model = TinyModel()
    state, current = EncoderExport(model)(tensor([[[0], [1]]]), tensor([[[0, 1], [2, 3]]]))
    next_state, next_readings = StepExport(model)(state, tensor([[4]]))
    np.testing.assert_array_equal(current.numpy(), [[2, 3]])
    np.testing.assert_array_equal(next_state.numpy(), [[6, 11]])
    np.testing.assert_array_equal(next_readings.numpy(), [[6, 11]])


def test_nonfinite_is_rejected_without_repair():
    with pytest.raises(FloatingPointError):
        rollout_from_state(TinyModel(), tensor([[float("nan"), 1]]), tensor([[[0]]]))


def test_wall_budget_stops_validation():
    with pytest.raises(TimeoutError):
        rollout_from_state(TinyModel(), tensor([[0, 1]]), tensor([[[0]]]), deadline=0)


def test_windows_exclude_targets_from_history_and_cannot_cross_boundary():
    u, y = small_data()
    up, yp, uf, yf = batch_windows(u[:8], y[:8], [2, 5], 2, 3)
    np.testing.assert_array_equal(yp[0], y[:2])
    np.testing.assert_array_equal(yf[0], y[2:5])
    np.testing.assert_array_equal(uf[-1], u[5:8].astype(np.float32))
    with pytest.raises(ValueError):
        batch_windows(u[:8], y[:8], [6], 2, 3)
    np.testing.assert_array_equal(valid_origins(8, 2, 3, 2), [2, 4])


def test_normalization_never_reads_validation_tail():
    u, y = small_data()
    norm = fit_normalization({"u": u, "y": y}, 8)
    modified = {"u": u.copy(), "y": y.copy()}
    modified["u"][8:] = 1e9
    modified["y"][8:] = -1e9
    for key, value in fit_normalization(modified, 8).items():
        np.testing.assert_array_equal(norm[key], value)


def test_perfect_constant_baseline_cannot_pass_improvement_gate():
    config = small_config()
    y = np.zeros((12, 2))
    arrays = {"full_indices": np.arange(2, 12), "full_predictions": y[2:]}
    for horizon in config.horizons:
        starts = valid_origins(len(y), 2, horizon, 2)
        arrays[f"rolling_{horizon}_starts"] = starts
        arrays[f"rolling_{horizon}_predictions"] = np.zeros((len(starts), horizon, 2))
    report = score_predictions(arrays, y, np.ones(2), config)
    assert report["passed"] is False
    assert report["gates"]["rolling_3"] == [False, False]
    assert report["metrics"]["rolling_3"]["ratio"] == [None, None]


def test_xlsx_import_preserves_negative_values_and_rejects_bad_time(tmp_path):
    path = tmp_path / "fixture.xlsx"
    book = Workbook()
    book.active.title = "Sheet1"
    book.active.append(HEADERS)
    book.active.append([0, -.02, -.15, 0])
    book.active.append([.1, .1, .2, 100])
    book.save(path)
    data = read_recording(path, 2)
    np.testing.assert_array_equal(data["y"][0], [-.02, -.15])
    book.active["A3"] = .2
    book.save(path)
    with pytest.raises(ValueError, match="Time"):
        read_recording(path, 2)


def test_changed_frozen_configuration_is_rejected():
    config = Config().to_dict()
    config["max_updates"] = 2
    with pytest.raises(ValueError, match="approved"):
        Config.from_dict(config)


def test_stability_commands_and_empirical_guard_block_drift():
    config = replace(small_config(), stability_steps=12, stability_switch_steps=3, fit_rows=8)
    u, y = small_data()
    commands = command_cases(config)
    np.testing.assert_array_equal(commands["alternating_0_100"].ravel(), [0, 0, 0, 100, 100, 100, 0, 0, 0, 100, 100, 100])
    arrays, report = evaluate_stability(TinyModel(), {"u": u, "y": y}, config)
    assert report["physical_accuracy_established"] is False
    assert report["cases"]["constant_0"]["passed"] is True
    assert report["cases"]["constant_100"]["finite"] is True
    assert report["cases"]["constant_100"]["within_bounds"] is False
    assert report["passed"] is False
    assert arrays["latents_constant_100"].shape == (13, 2)


def test_onnx_encoder_and_step_match_complete_synthetic_rollout(tmp_path):
    from .export import export_networks, verify_export

    config = small_config()
    u, y = small_data()
    class InputUsingModel(TinyModel):
        def encoder(self, upast, ypast):
            return ypast[:, -1] + torch.cat([upast[:, -1], upast[:, -1]], dim=1)

    model = InputUsingModel()
    reference = prediction_arrays(model, u, y, config)
    export_networks(model, {"u": u, "y": y}, config, tmp_path)
    predictions, latents = verify_export(tmp_path, {"u": u, "y": y}, reference, config)
    np.testing.assert_allclose(predictions, reference["full_predictions"], atol=1e-6)
    np.testing.assert_allclose(latents, reference["full_latents"], atol=1e-6)
