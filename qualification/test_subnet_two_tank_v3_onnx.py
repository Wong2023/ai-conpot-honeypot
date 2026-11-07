"""Synthetic v3 graph-export check; no training, datasets, or model promotion."""

from pathlib import Path
import tempfile
from types import SimpleNamespace

import numpy as np
import onnx
import onnxruntime as ort
import torch

from qualification.subnet_two_tank.model import EncoderExport, StepExport
from qualification.subnet_two_tank_v3.model import configure_cpu, create_model


def test_actual_velocity_model_onnx_preserves_ols_and_kinematic_state_carry():
    """Check fixed-batch exports separately; production still exports batch one."""
    config = SimpleNamespace(history=100, nx=4, dt=.1, hidden_layers=2,
                             hidden_nodes=64, cpu_threads=2)
    configure_cpu(config, 0)
    normalization = {"u_mean": np.array([50.]), "u_std": np.array([20.]),
                     "y_mean": np.array([3., 6.]), "y_std": np.array([2., 4.])}
    model = create_model(config, normalization).eval()
    encoder_module, step_module = EncoderExport(model).eval(), StepExport(model).eval()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    offset = np.array([[.4, -.8], [.1, 1.1], [1.2, -2.1]], dtype=np.float32)
    nonzero_slopes = np.array([[.05, -.02], [0., .12], [-.03, .01]], dtype=np.float32)
    with tempfile.TemporaryDirectory(prefix="subnet-v3-synthetic-onnx-") as temporary:
        for batch in (1, 3):
            directory = Path(temporary) / str(batch)
            directory.mkdir()
            times = np.arange(config.history, dtype=np.float32)[None, :, None] * config.dt
            sample_y = offset[:batch, None, :] + times * nonzero_slopes[:batch, None, :]
            sample_y = sample_y * np.array([2., 4.], dtype=np.float32) + np.array([3., 6.], dtype=np.float32)
            past_u = np.full((batch, config.history, 1), 70., dtype=np.float32)
            command = np.full((batch, 1), 25., dtype=np.float32)
            with torch.no_grad():
                sample_state, _ = encoder_module(torch.from_numpy(past_u), torch.from_numpy(sample_y))
            torch.onnx.export(encoder_module,
                (torch.from_numpy(past_u), torch.from_numpy(sample_y)),
                str(directory / "encoder.onnx"),
                input_names=["past_commands", "past_readings"],
                output_names=["state", "readings"], opset_version=17, dynamo=False)
            torch.onnx.export(step_module, (sample_state, torch.from_numpy(command)),
                str(directory / "step.onnx"), input_names=["state", "command"],
                output_names=["next_state", "next_readings"], opset_version=17, dynamo=False)
            for name in ("encoder.onnx", "step.onnx"):
                onnx.checker.check_model(onnx.load(str(directory / name)))
            encoder = ort.InferenceSession(str(directory / "encoder.onnx"), options,
                                            providers=["CPUExecutionProvider"])
            step = ort.InferenceSession(str(directory / "step.onnx"), options,
                                         providers=["CPUExecutionProvider"])
            for slopes in (np.zeros_like(nonzero_slopes[:batch]), nonzero_slopes[:batch]):
                past_y = offset[:batch, None, :] + times * slopes[:, None, :]
                past_y = np.ascontiguousarray(past_y * np.array([2., 4.], dtype=np.float32)
                                             + np.array([3., 6.], dtype=np.float32))
                state, readings = encoder.run(None, {"past_commands": past_u, "past_readings": past_y})
                with torch.no_grad():
                    torch_state, torch_readings = encoder_module(torch.from_numpy(past_u), torch.from_numpy(past_y))
                expected_state = np.concatenate((offset[:batch] + config.history * config.dt * slopes,
                                                 10. * slopes), axis=1)
                np.testing.assert_allclose(state, expected_state, rtol=1e-5, atol=1e-5)
                np.testing.assert_allclose(state, torch_state.numpy(), rtol=1e-5, atol=1e-5)
                np.testing.assert_allclose(readings, torch_readings.numpy(), rtol=1e-5, atol=1e-5)
                for tick in range(12):
                    command[:] = (0., 100., 50.)[tick % 3]
                    # Independent explicit-Euler expectation for the initial
                    # trainable -0.1/s velocity damping; there is no flow law.
                    expected_state = np.concatenate((
                        expected_state[:, :2] + config.dt * expected_state[:, 2:] / 10.,
                        expected_state[:, 2:] * (1. - config.dt * .1)), axis=1)
                    state, readings = step.run(None, {"state": state, "command": command})
                    with torch.no_grad():
                        torch_state, torch_readings = step_module(torch_state, torch.from_numpy(command))
                    np.testing.assert_allclose(state, expected_state, rtol=1e-5, atol=1e-5)
                    np.testing.assert_allclose(state, torch_state.numpy(), rtol=1e-5, atol=1e-5)
                    np.testing.assert_allclose(readings, torch_readings.numpy(), rtol=1e-5, atol=1e-5)
                    expected_readings = expected_state[:, :2] * np.array([2., 4.]) + np.array([3., 6.])
                    np.testing.assert_allclose(readings, expected_readings, rtol=1e-5, atol=1e-5)
