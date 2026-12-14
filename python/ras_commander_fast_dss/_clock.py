"""Fixed write clock: byte-identical output from repeated identical writes.

Every native writer stamps the time of the write into the file: DSS7 records carry
last-write times (the file header and each record's info block), DSS6 records a write date
and time. Two identical writes made at different times therefore give files that differ
in those bytes only (14 bytes for a small DSS7 batch). :func:`set_write_clock` and the
:func:`write_clock` context manager fix that time, so tests and reproducible pipelines can
compare output files byte for byte.

The clock is process-wide: while it is fixed, every native write of every thread in the
process stamps the fixed time. It changes no stored value; only the write-time stamps
differ from a write with the system clock.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import re
import threading
from typing import Any, Iterator, Optional, Union

import numpy as np
import pandas as pd

from . import _native

#: What :func:`set_write_clock` accepts: ``None``, milliseconds since 1970-01-01 UTC, or a
#: time (``datetime``, ``pandas.Timestamp``, ``numpy.datetime64``, ISO string).
WriteClock = Union[None, int, _dt.datetime, pd.Timestamp, np.datetime64, str]

# i64::MIN means "no fixed clock" to the engine.
_I64_MIN = -(2**63)
_I64_MAX = 2**63 - 1

_lock = threading.Lock()
_current: Optional[int] = None


_SUB_MS_FRAC_RE = re.compile(r"[.,]\d{3}(\d+)")


def _to_ms(when: Any) -> Optional[int]:
    if when is None:
        return None
    if isinstance(when, (bool, np.bool_)):
        raise TypeError("the write clock must be None, an int (milliseconds) or a time, not bool")
    if isinstance(when, (int, np.integer)):
        ms = int(when)
    elif isinstance(when, (float, complex, np.floating, np.complexfloating)):
        raise TypeError(
            "the write clock must be None, an int (milliseconds since 1970-01-01 UTC) or "
            f"a time (datetime, pandas.Timestamp, numpy.datetime64, ISO string), not {when!r}"
        )
    else:
        try:
            ts = pd.Timestamp(when)
        except (TypeError, ValueError) as e:
            raise TypeError(
                "the write clock must be None, an int (milliseconds since 1970-01-01 UTC) or "
                f"a time (datetime, pandas.Timestamp, numpy.datetime64, ISO string), not {when!r}"
            ) from e
        if ts is pd.NaT:
            raise ValueError("the write clock cannot be NaT")
        if isinstance(when, str):
            m = _SUB_MS_FRAC_RE.search(when)
            if m and any(ch != "0" for ch in m.group(1)):
                raise ValueError(
                    f"the write clock must be a whole number of milliseconds; {when!r} is not "
                    "(nothing is rounded)"
                )
        # A naive time is UTC; an aware one is converted to UTC.
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
        if ts.nanosecond != 0 or ts.microsecond % 1000 != 0:
            raise ValueError(
                f"the write clock must be a whole number of milliseconds; {when!r} is not "
                "(nothing is rounded)"
            )
        ts_ms = ts.as_unit("ms") if hasattr(ts, "as_unit") else ts
        ms = int(ts_ms.asm8.astype("datetime64[ms]").astype(np.int64))
    if not (_I64_MIN < ms <= _I64_MAX):
        raise ValueError(f"write clock {ms} ms is out of range")
    return ms


def set_write_clock(when: WriteClock) -> Optional[int]:
    """Fix the time every native writer of this process stamps on what it writes.

    Parameters
    ----------
    when:
        ``None`` returns to the system clock (the default state). An ``int`` is
        milliseconds since 1970-01-01 00:00 UTC. A ``datetime``, ``pandas.Timestamp``,
        ``numpy.datetime64`` or ISO string is converted to that: a naive time is taken as
        UTC and an aware one is converted to UTC. The time must be a whole number of
        milliseconds (nothing is rounded).

    Returns
    -------
    int or None
        The clock in effect before the call, in milliseconds, or ``None`` for the system
        clock. Pass it back to restore it; :func:`write_clock` does this for you.

    The clock is process-wide, not per file or per call: it applies to every write of every
    thread until it is set again. Two identical writes into two new files made with the
    same fixed clock produce byte-identical files, on DSS7 as on DSS6. Stored values are not
    affected; only the write-time stamps (DSS7 last-write times, DSS6 write date and time)
    are.

    The clock is the engine's own setting; a value set by other code in the process through
    the private ``_native`` hook is not seen by the value this function returns.
    """
    global _current
    ms = _to_ms(when)
    with _lock:
        previous = _current
        _native._set_write_clock(ms)
        _current = ms
    return previous


@contextlib.contextmanager
def write_clock(when: WriteClock) -> Iterator[Optional[int]]:
    """Context manager: :func:`set_write_clock` on entry, the previous clock restored on exit.

    Yields the fixed clock in milliseconds (or ``None``)::

        with ras_commander_fast_dss.write_clock("2024-01-01T00:00:00"):
            ras_commander_fast_dss.write_batch(path, records)

    The clock is process-wide while the block runs (see :func:`set_write_clock`); do not
    rely on it from several threads that want different clocks.
    """
    ms = _to_ms(when)
    previous = set_write_clock(ms)
    try:
        yield ms
    finally:
        set_write_clock(previous)


__all__ = ["set_write_clock", "write_clock", "WriteClock"]
