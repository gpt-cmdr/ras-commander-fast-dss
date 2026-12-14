"""Public write clock and replace mode for regular series. Synthetic data in ``tmp_path`` only.

Write clock (``set_write_clock`` / ``write_clock``): two identical ``write_batch`` exports into
two new files, made more than a second apart, are byte-identical on DSS7 and on DSS6 with the
clock fixed, and differ without it (the DSS7 gap: write-time stamps).

Replace mode (``mode="replace"``): a long series rewritten by a shorter one leaves no value of
the long one in the blocks the short one touches, on DSS6 and DSS7, through
``write_timeseries``, ``write_batch`` and ``DssFile``; ``"merge"`` stays the default and keeps
the earlier tail.
"""

from __future__ import annotations

import datetime as dt
import time

import numpy as np
import pandas as pd
import pytest

import ras_commander_fast_dss as dss
from ras_commander_fast_dss import _native

TS = dict(units="CFS", data_type="INST-VAL")
PATH = "/SYN/RIVER/FLOW//1HOUR/RUN/"
START = "01JAN2021 01:00"
CLOCK = 1_700_000_000_000

LONG = np.arange(100, dtype=np.float32) + 1000
SHORT = np.arange(40, dtype=np.float32) + 2000


@pytest.fixture(autouse=True)
def system_clock_after():
    yield
    dss.set_write_clock(None)


def records():
    vals = np.linspace(10.0, 20.0, 24 * 40).astype(np.float32)
    return [
        dict(kind="timeseries", pathname="/SYN/A/STAGE//1HOUR/RUN/", values=vals,
             start="15JAN2021 01:00", units="FT", data_type="INST-VAL"),
        dict(kind="timeseries", pathname="/SYN/A/FLOW//15MIN/RUN/",
             values=np.arange(200, dtype=np.float64) * 0.25, start="31JAN2021 20:00", **TS),
        dict(kind="timeseries", pathname="/SYN/A/FLOW-CUM//1HOUR/RUN/",
             values=np.cumsum(np.ones(30)), start=START, units="AC-FT", data_type="INST-CUM"),
        dict(kind="paired_data", pathname="/SYN/A/STAGE-FLOW///RUN/",
             x=np.array([0.0, 1.0, 2.0]), y=np.array([0.0, 50.0, 125.0]),
             x_units="FT", x_type="LINEAR", y_units="CFS", y_type="LINEAR"),
    ]


def same_series(a, b, pathname):
    """The series reads back the same (times, values, units, type) from both files."""
    x, y = dss.read_timeseries(a, pathname), dss.read_timeseries(b, pathname)
    np.testing.assert_array_equal(x.index.to_numpy(), y.index.to_numpy())
    np.testing.assert_array_equal(x["value"].to_numpy(), y["value"].to_numpy())
    for key in ("units", "type", "interval"):
        assert x.attrs[key] == y.attrs[key]


def export(path, version):
    dss.create(path, version=version)
    dss.write_batch(path, records(), version=version)


# -- write clock ---------------------------------------------------------------------


@pytest.mark.parametrize("version", [7, 6])
def test_fixed_clock_makes_identical_exports_byte_identical(tmp_path, version):
    a, b = tmp_path / "a.dss", tmp_path / "b.dss"
    with dss.write_clock(CLOCK):
        export(a, version)
        time.sleep(1.1)  # past a whole second: DSS6 stamps seconds, DSS7 milliseconds
        export(b, version)
    assert a.stat().st_size == b.stat().st_size
    assert a.read_bytes() == b.read_bytes()


@pytest.mark.parametrize("version", [7, 6])
def test_system_clock_stamps_differ(tmp_path, version):
    """The gap the fixed clock closes: the same export at another time differs in bytes."""
    a, b = tmp_path / "a.dss", tmp_path / "b.dss"
    export(a, version)
    time.sleep(1.1)
    export(b, version)
    ra, rb = a.read_bytes(), b.read_bytes()
    assert len(ra) == len(rb)
    assert ra != rb
    # Only stamps differ: every record reads back the same.
    for rec in records():
        if rec["kind"] == "timeseries":
            same_series(a, b, rec["pathname"])


def test_set_write_clock_returns_previous_and_accepts_times():
    assert dss.set_write_clock(CLOCK) is None
    assert dss.set_write_clock(dt.datetime(2023, 11, 14, 22, 13, 20)) == CLOCK
    # A naive time is UTC; an aware one is converted.
    aware = dt.datetime(2023, 11, 14, 23, 13, 20, tzinfo=dt.timezone(dt.timedelta(hours=1)))
    assert dss.set_write_clock(aware) == CLOCK
    assert dss.set_write_clock("2023-11-14T22:13:20Z") == CLOCK
    assert dss.set_write_clock(np.datetime64("2023-11-14T22:13:20.000")) == CLOCK
    # Outside int64 nanosecond range (year 3000): must not overflow via .value.
    y3000_ms = 32_503_680_000_000
    assert dss.set_write_clock(pd.Timestamp(y3000_ms, unit="ms")) == CLOCK
    assert dss.set_write_clock(None) == y3000_ms
    assert dss.set_write_clock(None) is None


def test_write_clock_context_restores_previous():
    dss.set_write_clock(CLOCK)
    with dss.write_clock("2024-01-01") as ms:
        assert ms == 1_704_067_200_000
        with dss.write_clock(None) as inner:
            assert inner is None
        assert dss.set_write_clock(ms) == ms
    assert dss.set_write_clock(None) == CLOCK


@pytest.mark.parametrize(
    "bad, exc",
    [
        (True, TypeError),
        (0.0005, TypeError),
        (0.0, TypeError),
        (np.float64(1.0), TypeError),
        (object(), TypeError),
        ("2024-01-01T00:00:00.0005", ValueError),  # not whole milliseconds
        ("2024-01-01T00:00:00.0000000001", ValueError),  # sub-nanosecond fraction
        (pd.Timestamp("2024-01-01T00:00:00.000000001"), ValueError),  # sub-ms nanoseconds
        (pd.NaT, ValueError),
        (-(2**63), ValueError),
    ],
)
def test_set_write_clock_refusals(bad, exc):
    with pytest.raises(exc):
        dss.set_write_clock(bad)
    # A refused value changes nothing.
    assert dss.set_write_clock(None) is None


def test_fixed_clock_is_the_engine_clock(tmp_path):
    """The public clock drives the same engine setting as the private hook."""
    a, b = tmp_path / "a.dss", tmp_path / "b.dss"
    dss.set_write_clock(CLOCK)
    export(a, 7)
    dss.set_write_clock(None)
    _native._set_write_clock(CLOCK)
    try:
        export(b, 7)
    finally:
        _native._set_write_clock(None)
    assert a.read_bytes() == b.read_bytes()


def test_features_and_exports():
    assert {"write_clock", "write_ts_replace_mode"} <= dss.FEATURES
    for name in ("set_write_clock", "write_clock", "STORE_MODES"):
        assert name in dss.__all__ and hasattr(dss, name)
    assert dss.STORE_MODES == ("merge", "replace")


# -- replace mode --------------------------------------------------------------------


def values(path, pathname=PATH):
    return dss.read_timeseries(path, pathname)["value"].to_numpy()


def new_file(tmp_path, name, version):
    f = tmp_path / name
    dss.create(f, version=version)
    return f


@pytest.mark.parametrize("version", [7, 6])
def test_merge_default_keeps_earlier_tail(tmp_path, version):
    f = new_file(tmp_path, "m.dss", version)
    dss.write_timeseries(f, PATH, LONG, start=START, version=version, **TS)
    dss.write_timeseries(f, PATH, SHORT, start=START, version=version, **TS)
    got = values(f)
    assert len(got) == len(LONG)
    np.testing.assert_array_equal(got[:40], SHORT)
    np.testing.assert_array_equal(got[40:], LONG[40:])


@pytest.mark.parametrize("version", [7, 6])
def test_replace_leaves_no_earlier_tail(tmp_path, version):
    f = new_file(tmp_path, "r.dss", version)
    dss.write_timeseries(f, PATH, LONG, start=START, version=version, **TS)
    rep = dss.write_timeseries(f, PATH, SHORT, start=START, version=version, mode="replace", **TS)
    assert [b["outcome"] for b in rep["blocks"]] == ["replaced"]
    got = values(f)
    np.testing.assert_array_equal(got, SHORT)
    # Untrimmed: every position after the short series is missing.
    raw = dss.read_timeseries(f, PATH, "01JAN2021 01:00", "05JAN2021 04:00",
                              trim_missing=False)["value"].to_numpy()
    assert len(raw) == len(LONG)
    assert np.isnan(raw[40:]).all()
    # The same as the short write into a new file.
    fresh = new_file(tmp_path, "fresh.dss", version)
    dss.write_timeseries(fresh, PATH, SHORT, start=START, version=version, **TS)
    same_series(f, fresh, PATH)


@pytest.mark.parametrize("version", [7, 6])
def test_replace_does_not_keep_width_or_quality(tmp_path, version):
    f = new_file(tmp_path, "w.dss", version)
    dss.write_timeseries(f, PATH, LONG.astype(np.float64), start=START, version=version,
                         quality=np.ones(len(LONG), dtype=np.int32), **TS)
    dss.write_timeseries(f, PATH, SHORT, start=START, version=version, mode="replace", **TS)
    attrs = dss.read_timeseries(f, PATH, extra_attrs=True).attrs
    assert attrs["record_type"] == 100  # float again, as a new write of floats
    df = dss.read_timeseries(f, PATH, include_quality=True)
    assert "quality" not in df.columns
    np.testing.assert_array_equal(df["value"].to_numpy(), SHORT)


@pytest.mark.parametrize("version", [7, 6])
def test_replace_keeps_blocks_the_series_does_not_touch(tmp_path, version):
    """Replace works per block: a later block of the earlier write is not deleted."""
    f = new_file(tmp_path, "b.dss", version)
    long = np.arange(24 * 40, dtype=np.float32)  # January and February
    dss.write_timeseries(f, PATH, long, start=START, version=version, **TS)
    dss.write_timeseries(f, PATH, SHORT, start=START, version=version, mode="replace", **TS)
    jan = dss.read_timeseries(f, PATH, "01JAN2021 01:00", "01FEB2021 00:00")["value"].to_numpy()
    np.testing.assert_array_equal(jan, SHORT)
    feb = dss.read_timeseries(f, PATH, "01FEB2021 01:00", "10FEB2021 00:00")["value"].to_numpy()
    np.testing.assert_array_equal(feb, long[31 * 24:])


@pytest.mark.parametrize("version", [7, 6])
def test_write_batch_mode_replace(tmp_path, version):
    f = new_file(tmp_path, "batch.dss", version)
    irr = "/SYN/G/STAGE//IR-MONTH/RUN/"
    dss.write_batch(f, [
        dict(kind="timeseries", pathname=PATH, values=LONG, start=START, **TS),
        dict(kind="timeseries", pathname="/SYN/B/FLOW//1HOUR/RUN/", values=LONG, start=START,
             **TS),
        dict(kind="timeseries", pathname=irr, values=np.array([1.0, 2.0], dtype=np.float32),
             times=["02JAN2021 01:00", "03JAN2021 01:00"], units="FT", data_type="INST-VAL"),
    ], version=version)
    dss.write_batch(f, [
        dict(kind="timeseries", pathname=PATH, values=SHORT, start=START, **TS),
        # A record's own mode wins over the batch default.
        dict(kind="timeseries", pathname="/SYN/B/FLOW//1HOUR/RUN/", values=SHORT, start=START,
             mode="merge", **TS),
        # Irregular records are not affected by the batch mode.
        dict(kind="timeseries", pathname=irr, values=np.array([5.0], dtype=np.float32),
             times=["02JAN2021 01:00"], units="FT", data_type="INST-VAL"),
    ], version=version, mode="replace")
    np.testing.assert_array_equal(values(f), SHORT)
    merged = values(f, "/SYN/B/FLOW//1HOUR/RUN/")
    np.testing.assert_array_equal(merged[40:], LONG[40:])
    np.testing.assert_array_equal(values(f, irr), [5.0, 2.0])


@pytest.mark.parametrize("version", [7, 6])
def test_dssfile_replace_and_per_record_mode(tmp_path, version):
    f = new_file(tmp_path, "s.dss", version)
    with dss.open(f) as h:
        h.write_timeseries(PATH, LONG, start=START, **TS)
        h.write_batch([dict(kind="timeseries", pathname=PATH, values=SHORT, start=START,
                            mode="replace", **TS)])
        np.testing.assert_array_equal(h.read_timeseries(PATH)["value"].to_numpy(), SHORT)
        h.write_timeseries(PATH, LONG, start=START, **TS)
        h.write_timeseries(PATH, SHORT, start=START, mode="replace", **TS)
        np.testing.assert_array_equal(h.read_timeseries(PATH)["value"].to_numpy(), SHORT)


@pytest.mark.parametrize("version", [7, 6])
def test_replace_with_fixed_clock_is_deterministic(tmp_path, version):
    """Long then short with replace, twice: byte-identical files with the clock fixed."""
    outs = []
    with dss.write_clock(CLOCK):
        for name in ("a.dss", "b.dss"):
            f = new_file(tmp_path, name, version)
            dss.write_batch(f, [dict(kind="timeseries", pathname=PATH, values=LONG, start=START,
                                     **TS)], version=version)
            dss.write_batch(f, [dict(kind="timeseries", pathname=PATH, values=SHORT, start=START,
                                     **TS)], version=version, mode="replace")
            outs.append(f.read_bytes())
    assert outs[0] == outs[1]


@pytest.mark.parametrize("version", [7, 6])
def test_replace_refusals_leave_file_unchanged(tmp_path, version):
    f = new_file(tmp_path, "x.dss", version)
    dss.write_timeseries(f, PATH, LONG, start=START, version=version, **TS)
    before = f.read_bytes()
    with pytest.raises(ValueError, match="mode must be one of"):
        dss.write_timeseries(f, PATH, SHORT, start=START, version=version, mode="truncate", **TS)
    with pytest.raises(ValueError, match="mode must be one of"):
        dss.write_batch(f, [dict(kind="timeseries", pathname=PATH, values=SHORT, start=START,
                                 **TS)], version=version, mode="Replace")
    with pytest.raises(ValueError, match='mode="replace" applies to regular-interval'):
        dss.write_timeseries(f, "/SYN/G/STAGE//IR-MONTH/RUN/", np.array([1.0]),
                             times=["02JAN2021 01:00"], version=version, mode="replace",
                             units="FT", data_type="INST-VAL")
    with pytest.raises(ValueError, match='mode="replace" applies to regular-interval'):
        dss.write_batch(f, [dict(kind="timeseries", pathname="/SYN/G/STAGE//IR-MONTH/RUN/",
                                 values=np.array([1.0]), times=["02JAN2021 01:00"],
                                 mode="replace", units="FT", data_type="INST-VAL")],
                        version=version)
    with pytest.raises(ValueError, match='mode="replace" applies to regular-interval'):
        dss.write_timeseries(f, PATH, SHORT, start=START, version=version, mode="replace",
                             quality=np.ones((len(SHORT), 2), dtype=np.int32), **TS)
    assert f.read_bytes() == before


@pytest.mark.parametrize("version", [7, 6])
def test_replace_and_merge_accept_width1_2d_quality(tmp_path, version):
    q1d = (np.arange(len(SHORT), dtype=np.int32) % 7) + 1
    q2d = q1d.reshape(-1, 1)
    # Replace mode: (n, 1) matches 1-D (n,) and leaves no earlier tail.
    f_1d = new_file(tmp_path, f"q1d_v{version}.dss", version)
    f_2d = new_file(tmp_path, f"q2d_v{version}.dss", version)
    for f, q in ((f_1d, q1d), (f_2d, q2d)):
        dss.write_timeseries(f, PATH, LONG, start=START, version=version, **TS)
        dss.write_timeseries(f, PATH, SHORT, start=START, version=version, mode="replace",
                             quality=q, **TS)
    d1 = dss.read_timeseries(f_1d, PATH, include_quality=True)
    d2 = dss.read_timeseries(f_2d, PATH, include_quality=True)
    np.testing.assert_array_equal(d2["value"].to_numpy(), SHORT)
    np.testing.assert_array_equal(d2["quality"].to_numpy(), q1d)
    np.testing.assert_array_equal(d1["value"].to_numpy(), d2["value"].to_numpy())
    np.testing.assert_array_equal(d1["quality"].to_numpy(), d2["quality"].to_numpy())
    # Merge mode: (n, 1) produces the same stored result as 1-D (n,).
    m_1d = new_file(tmp_path, f"m1d_v{version}.dss", version)
    m_2d = new_file(tmp_path, f"m2d_v{version}.dss", version)
    dss.write_timeseries(m_1d, PATH, SHORT, start=START, version=version, quality=q1d, **TS)
    dss.write_timeseries(m_2d, PATH, SHORT, start=START, version=version, quality=q2d, **TS)
    dm1 = dss.read_timeseries(m_1d, PATH, include_quality=True)
    dm2 = dss.read_timeseries(m_2d, PATH, include_quality=True)
    np.testing.assert_array_equal(dm1["value"].to_numpy(), dm2["value"].to_numpy())
    np.testing.assert_array_equal(dm1["quality"].to_numpy(), dm2["quality"].to_numpy())


def test_dss7_replace_refuses_stored_notes_and_multiword_quality_before_mutation(tmp_path):
    """DSS7 replace must not silently merge into stored notes or multi-word quality blocks."""
    from ras_commander_fast_dss.exceptions import DssUnsupportedRecordError

    vals3 = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    vals1 = np.array([9.0], dtype=np.float32)

    # 1) Stored character notes: refused on direct and batch replace (with or without quality).
    f_cn = new_file(tmp_path, "cnotes.dss", 7)
    dss.write_timeseries(f_cn, PATH, vals3, start=START, notes=["first", "second", "third"], **TS)
    before_cn = f_cn.read_bytes()
    for q in (None, np.array([7], dtype=np.int32), np.array([[7]], dtype=np.int32)):
        with pytest.raises(DssUnsupportedRecordError, match="notes"):
            dss.write_timeseries(f_cn, PATH, vals1, start=START, mode="replace", quality=q, **TS)
        with pytest.raises(DssUnsupportedRecordError, match="notes"):
            dss.write_batch(f_cn, [dict(kind="timeseries", pathname=PATH, values=vals1, start=START, quality=q, **TS)], mode="replace")
    assert f_cn.read_bytes() == before_cn

    # 2) Stored integer notes: refused on direct and batch replace (with or without quality).
    f_in = new_file(tmp_path, "inotes.dss", 7)
    dss.write_timeseries(f_in, PATH, vals3, start=START, notes=np.array([[10], [20], [30]], dtype=np.int32), **TS)
    before_in = f_in.read_bytes()
    for q in (None, np.array([7], dtype=np.int32), np.array([[7]], dtype=np.int32)):
        with pytest.raises(DssUnsupportedRecordError, match="notes"):
            dss.write_timeseries(f_in, PATH, vals1, start=START, mode="replace", quality=q, **TS)
        with pytest.raises(DssUnsupportedRecordError, match="notes"):
            dss.write_batch(f_in, [dict(kind="timeseries", pathname=PATH, values=vals1, start=START, quality=q, **TS)], mode="replace")
    assert f_in.read_bytes() == before_in

    # 3) Stored multi-word quality: incoming quality (1-D or (n, 1)) refused; plain no-quality replaces cleanly.
    f_mq = new_file(tmp_path, "mq.dss", 7)
    dss.write_timeseries(f_mq, PATH, vals3, start=START, quality=np.array([[1, 2], [3, 4], [5, 6]], dtype=np.int32), **TS)
    before_mq = f_mq.read_bytes()
    for q in (np.array([7], dtype=np.int32), np.array([[7]], dtype=np.int32)):
        with pytest.raises(DssUnsupportedRecordError, match="multi-word quality"):
            dss.write_timeseries(f_mq, PATH, vals1, start=START, mode="replace", quality=q, **TS)
        with pytest.raises(DssUnsupportedRecordError, match="multi-word quality"):
            dss.write_batch(f_mq, [dict(kind="timeseries", pathname=PATH, values=vals1, start=START, quality=q, **TS)], mode="replace")
    assert f_mq.read_bytes() == before_mq
    # Plain replace without incoming quality succeeds and leaves zero stale values or quality.
    dss.write_timeseries(f_mq, PATH, vals1, start=START, mode="replace", **TS)
    df = dss.read_timeseries(f_mq, PATH, include_quality=True)
    np.testing.assert_array_equal(df["value"].to_numpy(), vals1)
    assert "quality" not in df.columns
