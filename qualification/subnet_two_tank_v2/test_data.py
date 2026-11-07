"""Independent leakage and boundary checks using synthetic, time-tagged rows."""

from hashlib import sha256

import numpy as np
import pytest
from openpyxl import Workbook

from qualification.subnet_two_tank_v2 import data


def recording(length=300):
    index = np.arange(length, dtype=np.float64)
    return {
        "time": index * 0.1,
        "u": index[:, None],
        "y": np.column_stack((index, 2 * index - 5)),
    }


def workbook(path, rows=None, headers=data.HEADERS):
    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.append(headers)
    for row in rows or [(0.0, -0.2, 1.0, 0.0), (0.1, -0.1, 1.2, 100.0)]:
        sheet.append(row)
    book.save(path)
    book.close()


def test_declared_folds_cover_early_middle_and_late_without_shared_fit_rows():
    folds = data.development_folds()
    assert [fold.validation for fold in folds] == [
        (0, 7000),
        (7000, 14000),
        (14000, 21000),
    ]
    assert [fold.fit_segments for fold in folds] == [
        ((7100, 21000),),
        ((0, 6900), (14100, 21000)),
        ((0, 13900),),
    ]
    for fold in folds:
        ownership = np.zeros(21000, dtype=np.int8)
        for start, end in (
            *fold.fit_segments,
            fold.validation,
            *fold.excluded_segments,
        ):
            ownership[start:end] += 1
        np.testing.assert_array_equal(ownership, 1)
        assert fold.to_dict()["validation"] == fold.validation


def test_normalization_uses_only_fitting_rows_and_population_variance():
    source = recording()
    fold = data.development_folds(length=300, embargo=10)[1]
    fitting_indices = np.r_[0:90, 210:300]
    expected = {name: source[name][fitting_indices].copy() for name in ("u", "y")}
    source["u"][90:210] = 1e8
    source["y"][90:210] = -1e8
    norm = data.fit_normalization(source, fold.fit_segments)
    for name in ("u", "y"):
        np.testing.assert_allclose(norm[name + "_mean"], expected[name].mean(axis=0))
        np.testing.assert_allclose(
            norm[name + "_std"], expected[name].std(axis=0, ddof=0)
        )


def test_zero_variance_is_rejected_without_substituting_a_scale():
    source = recording()
    source["u"][:] = 0
    with pytest.raises(ValueError, match="positive variance"):
        data.fit_normalization(source, ((0, 100),))


def test_valid_origins_include_each_legal_endpoint_without_joining_segments():
    segments = ((0, 40), (60, 100))
    origins = data.valid_origins(segments, history=5, horizon=10)
    np.testing.assert_array_equal(origins, np.r_[5:31, 65:91])
    source = recording(100)
    upast, ypast, ufuture, yfuture = data.batch_windows(
        source["u"], source["y"], [30, 65], 5, 10, segments
    )
    np.testing.assert_array_equal(
        upast[:, :, 0], [np.arange(25, 30), np.arange(60, 65)]
    )
    np.testing.assert_array_equal(
        ufuture[:, :, 0], [np.arange(30, 40), np.arange(65, 75)]
    )
    np.testing.assert_array_equal(ypast[:, :, 0], upast[:, :, 0])
    np.testing.assert_array_equal(yfuture[:, :, 0], ufuture[:, :, 0])
    assert all(
        array.dtype == np.float32 and array.flags.c_contiguous
        for array in (upast, ypast, ufuture, yfuture)
    )


@pytest.mark.parametrize("origin", [4, 31, 40, 50, 60, 64, 91])
def test_history_or_future_entering_gap_is_rejected(origin):
    source = recording(100)
    with pytest.raises(ValueError, match="boundary|segment|validation"):
        data.batch_windows(
            source["u"], source["y"], [origin], 5, 10, ((0, 40), (60, 100))
        )


@pytest.mark.parametrize("origins", [[5.2], [True], [], [[5]], [2**64 - 1]])
def test_origins_cannot_be_silently_rounded_or_wrapped(origins):
    source = recording(100)
    with pytest.raises(ValueError):
        data.batch_windows(source["u"], source["y"], origins, 5, 10, ((0, 100),))


@pytest.mark.parametrize(
    "segments",
    [
        (),
        ((10, 10),),
        ((0, 50), (40, 100)),
        ((60, 100), (0, 40)),
        ((-1, 50),),
        ((0.5, 100),),
    ],
)
def test_invalid_fit_intervals_cannot_enter_sampler(segments):
    with pytest.raises(ValueError):
        data.valid_origins(segments, 5, 10)


def test_short_segments_are_skipped_without_forming_an_artificial_sequence():
    np.testing.assert_array_equal(
        data.valid_origins(((0, 10), (20, 50)), 5, 10, 3), np.arange(25, 41, 3)
    )
    with pytest.raises(ValueError, match="complete history"):
        data.valid_origins(((0, 10), (20, 30)), 5, 10)


def test_every_fold_supports_unbroken_long_training_and_validation_windows():
    source = recording(21000)
    for fold in data.development_folds():
        origins = data.valid_origins(fold.fit_segments, history=100, horizon=1200)
        for start, end in (fold.validation, *fold.excluded_segments):
            assert not np.any((origins - 100 < end) & (origins + 1200 > start))
        validation = data.slice_recording(source, fold.validation)
        local = data.valid_origins(((0, len(validation["time"])),), 100, 600, 100)
        assert len(local) == 64
        assert local[0] == 100
        assert local[-1] + 600 == 7000


def test_validation_copy_preserves_time_and_sensor_values_without_mutating_source():
    source = recording(100)
    sliced = data.slice_recording(source, (30, 70))
    np.testing.assert_array_equal(sliced["time"], source["time"][30:70])
    assert sliced["time"][0] == 3
    sliced["y"][:] = 999
    assert source["y"][30, 0] == 30


def test_parser_retains_negative_sensor_observations(tmp_path):
    path = tmp_path / "fixture.xlsx"
    workbook(path)
    parsed = data._read_recording(path, expected_rows=2)
    np.testing.assert_array_equal(parsed["y"][:, 0], [-0.2, -0.1])
    np.testing.assert_array_equal(parsed["u"][:, 0], [0, 100])


@pytest.mark.parametrize(
    "rows",
    [
        [(0, 1, 2, 0), (0.2, 2, 3, 10)],
        [(0, 1, 2, 0), (0.1, 2, 3, 101)],
        [(0, 1, 2, 0), (0.1, "=1+1", 3, 10)],
        [(0, 1, 2, 0), (0.1, True, 3, 10)],
        [(0, 1, 2, 0), (0.1, None, 3, 10)],
    ],
)
def test_parser_rejects_gaps_and_unreliable_cells(tmp_path, rows):
    path = tmp_path / "fixture.xlsx"
    workbook(path, rows)
    with pytest.raises(ValueError):
        data._read_recording(path, expected_rows=2)


def test_training_api_refuses_unrecognized_workbook_before_parsing(
    tmp_path, monkeypatch
):
    path = tmp_path / "other.xlsx"
    path.write_bytes(b"not the training workbook")
    monkeypatch.setattr(
        data,
        "_read_recording",
        lambda *args: pytest.fail("Unrecognized source was parsed"),
    )
    with pytest.raises(ValueError, match="SHA256"):
        data.read_training(path)


def test_training_api_applies_known_provenance_and_fixed_shape(tmp_path, monkeypatch):
    path = tmp_path / "fixture.xlsx"
    workbook(path)
    monkeypatch.setattr(data, "TRAINING_SHA256", sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(data, "TRAINING_ROWS", 2)
    parsed = data.read_training(path)
    assert parsed["y"].shape == (2, 2)


@pytest.mark.parametrize(
    "arguments",
    [
        {"length": 2},
        {"length": 300.5},
        {"embargo": -1},
        {"embargo": True},
        {"length": 30, "embargo": 30},
    ],
)
def test_fold_parameters_cannot_make_empty_or_ambiguous_fit_sets(arguments):
    with pytest.raises(ValueError):
        data.development_folds(**arguments)
