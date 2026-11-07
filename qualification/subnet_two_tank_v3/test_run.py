"""Guard evidence ranking and the final state, not model accuracy."""
from types import SimpleNamespace
import numpy as np
import pytest
import torch
from .run import quality, rollout


def test_quality_does_not_hide_one_failing_tank():
    report = {'metrics': {'full': {'nrmse': [.01, .60]},
              'rolling_300': {'ratio': [.1, .1]}, 'rolling_600': {'ratio': [.1, .1]}}}
    assert quality(report) == 2.


def test_nonfinite_last_advance_is_rejected():
    class Broken(torch.nn.Module):
        def encoder(self, up, yp): return torch.zeros((1,2))
        def h(self, x): return x
        def f(self, x, u): return x + float('inf')
    config = SimpleNamespace(history=2, horizons=(1,), rolling_stride=1)
    with pytest.raises(FloatingPointError, match='advanced latent'):
        rollout(Broken(), np.zeros((3,1)), np.zeros((3,2)), config)