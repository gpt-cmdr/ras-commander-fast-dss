"""DSS7 time-series writer: regular series and irregular series.

``create`` makes an empty DSS7 file; ``write_timeseries`` stores a regular-interval
series with HEC's default store semantics (storage flag 0): values replace the stored
values at the same times, the rest of each block is kept, and blocks follow HEC's
standard layout (``docs/format/dss7.md`` §7.2). An ``IR-`` E part
(``IR-Day`` .. ``IR-Century``) selects the irregular writer, which takes one time per
value and follows heclib's "replace" semantics (storage flag 1, what hecdss uses;
``docs/format/dss7.md`` §7.3).

Before every write the HEC lock words are tested; the write is refused with
:class:`~ras_commander_fast_dss.exceptions.DssLockedError` when any HEC process (HEC-RAS,
HEC-HMS, HEC-DSSVue, Monolith, hecdss, pydsstools) has the file open. The write lock is
held while writing.
"""

from __future__ import annotations

import contextvars
import os
import warnings
from pathlib import Path
from typing import Any, Dict, Optional, Union

import numpy as np
import pandas as pd

from . import _native
from ._time import TimeLike, to_hec_seconds

__all__ = ["create", "write_timeseries", "HEC_UNDEFINED_FLOAT"]

PathLike = Union[str, os.PathLike]

#: HEC's missing-value flag as written by current heclib: -FLT_MAX (dss7.md §7.6).
HEC_UNDEFINED_FLOAT = float(-np.finfo(np.float32).max)

_EPOCH = np.datetime64("1899-12-31T00:00:00", "s")

#: The native file of the ``DssFile`` whose ``write_*`` method is
#: running in this context. While it is set, the module-level writers pass it to the
#: native writer (``handle=``), which writes through that object's held read+write
#: handle instead of opening the path. Threads start with it unset.
_SESSION: "contextvars.ContextVar[Any]" = contextvars.ContextVar(
    "ras_commander_fast_dss_session", default=None
)


def _held() -> Dict[str, Any]:
    """``{"handle": native}`` inside a ``DssFile`` write, else ``{}``."""
    h = _SESSION.get()
    return {} if h is None else {"handle": h}


#: P76: while a batch write (:func:`ras_commander_fast_dss.write_batch`) prepares its
#: records, the single-record writers run as usual (every argument check and conversion)
#: but hand their native call to this collector instead of making it.
_COLLECT: "contextvars.ContextVar[Any]" = contextvars.ContextVar(
    "ras_commander_fast_dss_batch", default=None
)


def _native_write(name: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """Make the native write call ``name`` (``_native.<name>``), or, while a batch is
    being prepared, give it to the batch collector, which returns an empty report."""
    collect = _COLLECT.get()
    if collect is None:
        return getattr(_native, name)(*args, **kwargs)
    collect(name, args, kwargs)
    return {}


def _file_version(dss_file: PathLike) -> int:
    """DSS major version of ``dss_file``: inside a ``DssFile`` write, the version of the file
    the path names now (``NativeFile._write_version``: the held handle when it is still that
    file, so no new open); else from the file's header."""
    h = _SESSION.get()
    if h is not None:
        # The version of the file the path names now (through the held
        # handle when it still matches, else from the path), not the read view's; the
        # session write then checks it again on its handle before writing.
        return int(h._write_version())
    return int(_native.file_signature(os.fspath(dss_file))["version"])


def _check_version(version: int) -> None:
    if version == 6:
        raise NotImplementedError("writing DSS6 files is not supported yet")
    if version != 7:
        raise ValueError(f"version must be 7, not {version!r}")


def create(path: PathLike, version: int = 7, *, sync: Union[bool, str] = "end") -> Path:
    """Create an empty DSS7 file and return its path.

    The header defaults are those of an empty file created by HEC's ``hecdss`` 0.1.33
    (8192 hash slots, 200-word bins, version string ``7-JA``). An existing path is never
    replaced: ``FileExistsError``.

    ``version=6`` creates an empty DSS6 file with the layout HEC Monolith 3.3.27 gives a
    new DSS6 file (version string ``6-YO``, 2048 hash codes, 32 bins of 127 words a block).

    ``sync`` is the flush policy of :func:`write_timeseries`. The new file is written by
    one write and, by default, flushed once before this returns; ``"step"`` does the
    same, and only ``"none"`` (or ``False``) skips the flush.

    The file is written in full under a unique temporary name beside ``path`` and then
    published by a hard link that fails if ``path`` exists, so a process killed during
    the call leaves ``path`` absent or complete (``dss7.md`` §6, "New files"). When that
    cannot be done safely (a filesystem without hard links such as FAT or exFAT, a
    permission problem, too many links), it raises :class:`DssPublishError` (an
    ``OSError``) and ``path`` is not created; create the file on a filesystem with hard
    links and copy it.
    """
    sync = _sync_mode(sync)
    if version == 6:
        return _create6(path, sync)
    _check_version(version)
    p = Path(os.fspath(path))
    _native.create_dss7(str(p), sync=sync)
    return p


def repair(src: PathLike, dest: PathLike, *, sync: Union[bool, str] = "end") -> dict:
    """Copy every readable record of the DSS7 file ``src`` into a new DSS7 file ``dest``.

    DSS7 only: a DSS6 ``src`` raises ``DssFormatError`` and nothing is written. DSS6 has
    no copy-out repair. Instead, the next native write to a DSS6 file reconciles an
    interrupted write automatically, in place (see the ``sync`` notes of
    :func:`write_timeseries`).

    This is the safe path for a damaged file. Native writes reconcile an interrupted
    write exactly when the file was consistent before it; independent extra damage is
    refused only when cheap checks detect it (``docs/format/dss7.md`` §6: threat model
    and known limitations).

    ``src`` is opened read-only and never written. The records are found by one
    bounded discovery procedure: every bin of the bin-block chain and every hash-table
    slot, then the overflow word of every bin reached (empty bins included), as a hash
    lookup follows it. They are then read with the normal readers. ``complete`` means
    that every readable record this procedure reaches was copied and verified, equals
    one that was, or is listed in ``not_copied``. A pointer target it cannot classify
    is listed as not copied; bytes that no pointer reaches are out of scope. A bin
    block whose declared span does not fit in the file is reported as unclassified in
    ``not_copied`` and none of its bins is searched, whereas the catalog walk still
    lists whole bins from such a partial block, so records the catalog lists can be
    missing from ``dest``. Always check ``complete``. Each record's data areas, record type,
    dates and value counts are written unchanged with the normal writer into a new file;
    the write time, program name and version count are the new write's. The new file is
    read back, and every copied record must equal the source record it was copied from
    bit for bit, and decode identically where a decoder exists and either file's
    decodes, before the file is published. Write time, creation time, program name and
    version count are the new write's. For a pathname with several copies the lookup's
    is tried first, then each catalog copy; an alias counts only when its primary record
    is copied (``fallback_copies`` lists copies other than the preferred one). Time series in a source older than DSS
    version 7-HA use a deprecated layout and are reported in ``not_copied``.

    The new file is built under a temporary name next to ``dest`` and published at
    ``dest`` once every record selected for copying has been written and verified.

    **A partial recovery is published.** A successful return means the selected
    records were copied and verified and ``dest`` exists. It does not mean everything
    found was copied: records that could not be copied, or not kept under one pathname
    (a readable duplicate or identity conflict with a different payload), are listed in
    ``not_copied``. ``complete`` is then ``False`` and ``dest`` is still published.
    Always check ``complete`` and ``not_copied``. An existing ``dest`` raises
    ``FileExistsError``; nothing is ever replaced (hard link, else an atomic no-replace
    rename where available, else :class:`DssPublishError`, an ``OSError`` whose
    ``kept_path`` names the kept, verified copy). Other
    errors remove the temporary file. A copy killed before publication leaves ``src``
    unchanged, no ``dest``, and a ``.<name>.<pid>.<nanos>.<seq>.partial`` file that can
    be deleted. Each record is written under its own identity (the pathname its info block
    stores; an alias's primary). Only an alias or a pure case difference may change the
    name; a record whose info block names another record, or a duplicate with a
    different payload, is listed in ``not_copied`` (``complete`` is then false).

    Returns a dict: ``records_copied``, ``hidden_records_copied`` (records the source's
    catalog did not list), ``not_copied`` (``(pathname, reason)`` pairs),
    ``aliases_skipped``, ``duplicates_skipped``, ``fallback_copies``
    (``(pathname, source info address, reason)``), ``variants_copied``
    (``(found as, written as, "alias" | "case variant")``), ``ledger`` (one
    ``(pathname, info address or None, alias, outcome, detail)`` tuple per source
    candidate; ``outcome`` is ``"copied"``, ``"equal_to_copied"``,
    ``"unreadable_covered"`` or ``"not_copied"``), ``src_listed_records``,
    ``src_interrupted_write`` and ``complete`` (true exactly when no ledger entry is
    ``"not_copied"``). Whether hidden records come back is reported, not guaranteed; a
    complete copy is not an integrity certificate for ``src``.

    ``sync`` is the flush policy of :func:`write_timeseries`. ``dest`` is
    built under a temporary name no reader sees until it is published, so ``"end"`` (the
    default) and ``"step"`` both flush it **once**, after its last record and before it is
    verified and published; ``"none"`` (or ``False``) does not flush. In every mode it is
    published only after every selected record was written and verified. No power-loss
    claim is made for any mode.
    """
    sync = _sync_mode(sync)
    return _native.repair_dss7(str(Path(os.fspath(src))), str(Path(os.fspath(dest))), sync=sync)


def _values_array(values: Any, value_type: str, raw: bool) -> np.ndarray:
    arr = np.asarray(values)
    if arr.ndim != 1:
        raise ValueError("values must be one-dimensional")
    if arr.dtype.kind not in "fiub":
        raise ValueError(f"values must be numeric, not {arr.dtype}")
    if value_type == "auto":
        dtype = np.float32 if arr.dtype == np.float32 else np.float64
    elif value_type == "float":
        dtype = np.float32
    elif value_type == "double":
        dtype = np.float64
    else:
        raise ValueError('value_type must be "auto", "float" or "double"')
    # Refuse rather than convert silently: no float overflow to inf, no
    # integer that the target type cannot hold exactly, no infinities unless raw.
    with np.errstate(over="ignore", invalid="ignore"):
        # Snapshot even an already contiguous input: a batch generator may reuse it.
        out = np.array(arr, dtype=dtype, copy=True, order="C")
    if arr.dtype.kind in "iub":
        # Explicit range test (no reliance on how a platform casts out-of-range floats):
        # integers are exact in float32 up to 2**24 and in float64 up to 2**53.
        limit = 2**24 if dtype == np.float32 else 2**53
        if arr.dtype.kind == "u":
            too_big = (arr > limit).any() if arr.size else False
        else:
            too_big = ((arr > limit) | (arr < -limit)).any() if arr.size else False
        if too_big:
            raise ValueError(
                f"integer values do not fit {np.dtype(dtype).name} exactly; convert them first"
            )
    elif arr.dtype.kind == "f" and arr.dtype != np.dtype(dtype):
        src = arr.astype(np.float64)
        overflow = np.isinf(out) & np.isfinite(src)
        if overflow.any():
            i = int(np.nonzero(overflow)[0][0])
            raise ValueError(
                f"value {i} ({src[i]!r}) overflows {np.dtype(dtype).name}; use value_type='double'"
            )
    if not raw:
        if np.isinf(out).any():
            i = int(np.nonzero(np.isinf(out))[0][0])
            raise ValueError(
                f"value {i} is infinite; HEC has no infinity convention (pass raw=True to store "
                "the bits as given)"
            )
        out[np.isnan(out)] = dtype(HEC_UNDEFINED_FLOAT)
    return out


def _refuse_tz(value: Any, what: str) -> None:
    if isinstance(value, pd.DatetimeIndex):
        tz = value.tz
    elif isinstance(value, str):
        try:
            tz = pd.Timestamp(value).tzinfo
        except (ValueError, TypeError):
            tz = None  # HEC-style strings such as "01JAN2020 2400" carry no zone
    else:
        tz = getattr(value, "tzinfo", None)
    if tz is not None:
        raise ValueError(
            f"{what} is time-zone aware; DSS stamps are naive. Convert explicitly, for example "
            "index.tz_convert('Etc/GMT+6').tz_localize(None), and pass time_zone= to record "
            "the zone name"
        )


_NUMERIC_TIMES = (
    "times must be dates or times (datetime64, pandas Timestamps, datetime objects or "
    "strings such as '01JAN2021 0100'), not numbers: a number has no unit or epoch"
)


def _times_array(times: Any) -> np.ndarray:
    if isinstance(times, (str, bytes)):
        raise ValueError("times must be a sequence of dates or times, one per value")
    kind = getattr(getattr(times, "dtype", None), "kind", None)
    if kind in ("i", "u", "f", "b", "c"):
        raise ValueError(_NUMERIC_TIMES)
    if isinstance(times, (pd.DatetimeIndex, pd.Series)) or (
        isinstance(times, np.ndarray) and times.dtype.kind == "M"
    ):
        t = pd.DatetimeIndex(times)
        _refuse_tz(t, "times")
        if t.isna().any():
            raise ValueError(f"times[{int(np.nonzero(t.isna())[0][0])}] is not a time (NaT)")
        if (t.nanosecond != 0).any() or (t.microsecond != 0).any():
            raise ValueError("fractional seconds are not supported")
        secs = t.values.astype("datetime64[s]") - _EPOCH
        return secs.astype(np.int64)
    out = []
    for i, x in enumerate(times):
        if isinstance(x, (bool, int, float, np.number)):
            raise ValueError(_NUMERIC_TIMES)
        if x is None or (not isinstance(x, str) and pd.isna(x)):
            raise ValueError(f"times[{i}] is not a time ({x!r})")
        _refuse_tz(x, "times")
        out.append(to_hec_seconds(x))
    return np.array(out, dtype=np.int64)


def _precision(precision: Any) -> int:
    """Decimal places: an integer only (no silent truncation of 2.7 to 2)."""
    if isinstance(precision, (bool, np.bool_)) or not isinstance(precision, (int, np.integer)):
        raise ValueError(f"precision must be an integer (-1 for unset), not {precision!r}")
    return int(precision)


#: The names of the flush policies the writers accept as ``sync=``.
SYNC_MODES = ("end", "step", "none")


#: ``mode=`` names of :func:`write_timeseries` for regular-interval series.
STORE_MODES = ("merge", "replace")


def _store_mode(mode: Any) -> bool:
    """``True`` for ``mode="replace"``, ``False`` for ``"merge"``; anything else raises."""
    if not isinstance(mode, str) or mode not in STORE_MODES:
        raise ValueError(f"mode must be one of {STORE_MODES}, not {mode!r}")
    return mode == "replace"


def _replace_kw(replace: bool) -> Dict[str, Any]:
    """The native ``replace=`` keyword, given only when set (merge calls are unchanged)."""
    return {"replace": True} if replace else {}


def _sync_mode(sync: Any) -> str:
    """The ``sync=`` flush policy of the public writers as one of :data:`SYNC_MODES`.

    ``"end"`` (the default since 0.1.2), ``"step"`` and ``"none"`` are the
    three policies; ``True`` means ``"end"`` and ``False`` means ``"none"``. Nothing else
    is accepted, so a string such as ``"false"`` cannot weaken the default by accident.
    """
    if isinstance(sync, (bool, np.bool_)):
        return "end" if sync else "none"
    if isinstance(sync, str):
        if sync in SYNC_MODES:
            return sync
        raise ValueError(f'sync must be "end", "step", "none", True or False, not {sync!r}')
    raise TypeError(f'sync must be "end", "step", "none", True or False, not {sync!r}')


def write_timeseries(
    dss_file: PathLike,
    pathname: str,
    values: Any,
    *,
    start: Optional[TimeLike] = None,
    times: Any = None,
    units: str,
    data_type: str,
    quality: Any = None,
    time_zone: Optional[str] = None,
    precision: int = -1,
    value_type: str = "auto",
    raw: bool = False,
    version: int = 7,
    allow_undetectable_readers: bool = True,
    time_granularity: Optional[int] = None,
    notes: Any = None,
    sync: Union[bool, str] = "end",
    allow_unconfirmed_dss6_irregular_pattern: bool = False,
    mode: str = "merge",
) -> Dict[str, Any]:
    """Store a regular- or irregular-interval time series in an existing DSS7 file.

    Parameters
    ----------
    dss_file:
        Existing DSS7 file (create one with :func:`create`). Write only to files you own;
        never to a file HEC software has open.
    pathname:
        ``/A/B/C/D/E/F/``. E must be a standard regular interval (``1Hour``, ``15Minute``,
        ``1Day``, ``1Month``, ... or the DSS6 names ``1HOUR``, ``15MIN``, ``1MON``); D
        may be empty or a date and is replaced by each block's start date. Invalid
        pathnames raise ``ValueError``; nothing is truncated.
    values:
        1-D numeric values. ``float32`` input makes float (RTS) records and anything else
        double (RTD) records, unless ``value_type`` is ``"float"`` or ``"double"``.
        ``value_type="float"`` rounds float64 input to the nearest float32 (digits beyond
        float32 precision are lost; overflow to infinity and integers above 2**24 are
        refused). A
        ``pandas.Series`` with a ``DatetimeIndex`` supplies ``times`` when neither
        ``start`` nor ``times`` is given.
    start:
        Time of the first value (end-of-period stamp; ``"01JAN2020 2400"`` equals
        ``"02JAN2020 0000"``). A start between standard boundaries is kept as HEC's time
        offset.
    times:
        Alternative to ``start``: one stamp per value. They must be exactly regular for
        the E part (calendar steps for monthly and yearly data), else ``ValueError``.
    units, data_type:
        HEC units and type (``INST-VAL``, ``PER-AVER``, ``PER-CUM``, ``INST-CUM``).
    quality:
        Optional integer quality flag per value: a 1-D array of shape ``(n,)`` or a
        width-1 2-D array of shape ``(n, 1)`` stores one quality word per value (DSS6
        and DSS7). A 2-D array of shape ``(n, k)`` with ``k > 1`` stores ``k`` quality
        words per value (DSS7 only).
    notes:
        DSS7 only (DSS6 has no notes). One string per value (``""`` for no note,
        Latin-1, no NUL) stores character notes; an integer array of shape ``(n, k)``
        stores ``k`` integer-note words per value. As heclib stores them, notes make the
        block full length. A write without notes keeps stored character notes and drops
        stored integer notes in the block it merges with; a write whose window covers a
        whole block replaces the block, notes included.
    raw:
        By default ``NaN`` is stored as HEC's missing flag (-FLT_MAX). With ``raw=True``
        every value's bits are stored as given (NaN stays NaN). -901 and -902 are always
        stored as given; HEC treats them as missing.
    allow_undetectable_readers:
        Old-scheme DSS7 files cannot show whether HEC software has them open. By default
        the write goes ahead while the writer holds the lock, with a ``RuntimeWarning``. ``False`` refuses such files with
        :class:`~ras_commander_fast_dss.exceptions.DssLockedError` (``readers_undetectable``).
    time_granularity:
        Irregular series only: seconds per stored time unit, 1, 60, 3600 or 86400.
        ``None`` (default) chooses 60 when every time is a whole minute (always for
        ``IR-Century``) and 1 otherwise. Every time must be a whole multiple of an
        explicit granularity; nothing is rounded.
    sync:
        Flush policy: when the write is forced to storage (``fsync``). One of three
        names; a bool is also accepted.

        ``"end"`` (the default since 0.1.2; ``True`` means the same): one flush at the
        end of this call, before the write lock is released and the call returns. Nothing
        is flushed between the steps of the transaction.

        ``"step"``: a flush at every flush point of the transaction as well: after the
        record data together with the end-of-file flag (the data step has no flush of its
        own), the allocation header and in-progress marker, a new bin block's chain word,
        a catalog entry's body before the word that publishes it and that word itself,
        the counters, the link, the activation or retirement, and the cleared marker. A
        step with nothing to write flushes nothing, and the write ends with the same
        final flush. This was the default up to 0.1.1.

        ``"none"`` (``False`` means the same): no flush at all. Suited to scratch or
        regenerable files.

        What every mode keeps: the three make **the same writes in the same order**, each
        reaching the operating system as it is made, with the same in-progress marker.
        Under **process death** (the writing process killed at any point) an interrupted
        write therefore leaves the same states in every mode, and the next write
        reconciles it the same way (killed-process matrix ``crates/dss-core/tests/p64_kill.rs``).

        What no mode promises: **no power-loss claim is made for any mode.** After a
        power loss or an operating-system crash, an interrupted write may be missing,
        torn or out of order; with ``"none"`` that also holds for writes that had already
        returned. A normal write never repairs damage it did not cause; for a damaged
        DSS7 file the recovery path is :func:`repair`, which copies every readable record
        into a new file.

        DSS6 has no :func:`repair` (it refuses DSS6 files). After a DSS6 write is
        interrupted by process death, the next native write reconciles the file
        automatically, in place:

        - it rebuilds the header counters and clears the in-progress marker;
        - it cuts any bytes the interrupted write left past the file size in the header,
          once it has checked that no address the file stores reaches them
          (``dss6.md`` §9.3, "Physical tail").

        Either case sets ``reconciled_interrupted_write``. If such bytes exist and an
        address reaches them, or the file's structures cannot be followed, every write
        raises :class:`~ras_commander_fast_dss.exceptions.DssUnprovenTailError` before
        anything is written, and the file is unchanged. Recovery also refuses if its
        address proof exceeds the resource budget or cannot reserve memory; the message
        identifies the reason. HEC software may still read the file. Read or copy its records with HEC software, or write to another file.

    Pattern records (D part ``TS-...``, both versions): a regular E part stores the
    values positionally, with no ``start=`` (the only time accepted is the reader's
    convention, the first value at 01JAN3000 00:00); an ``IR-`` E part needs ``times=``
    as the reader returns them. The stored time offset is 0, as HEC stores it. HEC stores no
    quality or notes in a pattern, and DSS6 patterns are floats only. DSS6 irregular
    patterns (an ``IR-`` E part with a ``TS-`` D part, type 111) are written as ``zsitsi6.f``
    stores them but not confirmed by a HEC reader: Monolith 3.3.27 misreads the tested
    records from both writers, and no such record has been found in HEC-written files.
    They are therefore refused with
    :class:`~ras_commander_fast_dss.exceptions.DssUnsupportedRecordError` unless
    ``allow_unconfirmed_dss6_irregular_pattern=True`` (``FEATURES`` flag
    ``write_ts_dss6_irregular_pattern_opt_in``). The flag has no effect on any other record.

    Pseudo-regular series (E part ``~1Day``, both versions): irregular data with
    ``times=``, stored as HEC stores it (``~1Day`` on DSS7; ``IR-YEAR`` with the interval
    kept in the bin on DSS6).

    Irregular series: an E part ``IR-Day``, ``IR-Month``, ``IR-Year``,
    ``IR-Decade`` or ``IR-Century`` (any case) stores an irregular series. Give
    ``times=`` (or a ``Series`` with a ``DatetimeIndex``), one per value, strictly
    ascending; ``start=`` is refused, and so are duplicate times (heclib would store
    both). A ``00:00`` stamp is ``24:00`` of the previous day and lands in that day's
    block, as heclib stores it. ``IR-Century`` stores minutes, so its times must be whole
    minutes. Store semantics follow heclib's storage flag 1 ("replace", the flag hecdss
    uses): in each block the new values replace every stored value inside the new time
    window (first to last new time), stored values outside the window are kept, and
    existing blocks that lie wholly inside the window but receive no values are deleted
    (``outcome`` ``"deleted"``). Missing values are stored as given (irregular blocks are
    never trimmed). heclib 7-IU-15 and 7-JA drop some of the stored values after the
    window when more stored values precede the window than it replaces; this writer
    keeps them all.

    Kept values in a merged block (regular or irregular), as heclib stores them:
    a write without ``quality`` drops the quality of every value kept in the block
    (heclib reads the stored quality only when the new write has quality; with quality,
    kept values without stored quality get 0); the new ``units``, ``data_type``,
    ``time_zone`` and ``precision`` apply to the whole block, so values kept from an
    earlier write are relabeled without conversion. Write the full block with its
    quality, or the same units, to keep them.

    Refusals are checked for every block before any block is written: a refused write
    (``ValueError``, :class:`~ras_commander_fast_dss.exceptions.DssUnsupportedRecordError`)
    leaves the file unchanged.

    Crash safety (``docs/format/dss7.md`` §6): every block is its own transaction, ordered so that a
    killed process leaves the previous record intact or the new one complete; the next
    native write repairs an interrupted one (``reconciled_interrupted_write``). If a write
    is interrupted between publishing a new record's bin entry and linking a new bin, and
    HEC software writes to the file before any native write does, the unlinked entry
    stays listed in HEC catalogs (``zcheckFile`` reports it)
    until the next native write links it; an entry added to an existing bin and interrupted
    before the counters leaves ``knumberRecords`` one low until then. No bin is ever shared
    and no other record is affected. Not power-loss safe.

    mode:
        Regular-interval series only: how a block that is already stored is updated.

        ``"merge"`` (the default, unchanged): heclib's regular store. The new values
        replace the stored ones at their positions and every other stored value of the
        block is kept (see "Kept values in a merged block" above). A rewrite with fewer
        values therefore leaves the earlier write's values after its end in the last
        block it touches.

        ``"replace"``: every block the series touches is written as if the file did not
        hold it. Positions of the block outside the new series are missing, and the stored
        values, quality, width (float or double) and metadata of the block are not read or
        kept; the block reads back exactly as the same write into a new file. Blocks the
        series does not touch are left unchanged: a rewrite that ends in an earlier block
        than the stored series does leaves the later blocks in the file (no record is
        deleted). The checks on the stored record still apply (another record type,
        aliases, DSS7 notes or profile depths are refused as for a merge). DSS6 keeps a
        stored user header on any rewrite, as it does for a merge. DSS6 and DSS7.

        Irregular series, patterns, notes and multi-word quality take only ``"merge"``
        (irregular series already replace every stored value inside the new time window;
        see "Irregular series" above): ``"replace"`` raises ``ValueError`` for them.
    version:
        ``6`` writes to an existing DSS6 file (``DssFile.write_timeseries``
        passes the open file's version). DSS6 differences: E parts are the DSS6 or DSS7
        names of the minute-to-year intervals (no second intervals); an ``IR-DAY`` ..
        ``IR-CENTURY`` E part writes irregular data from ``times=`` (whole minutes), and
        values in the window from the first to the last time replace the stored ones
        (HEC's default); ``NaN`` is stored as -901 (``HEC_MISSING_DSS6``) unless ``raw``;
        units and type are at most 8 characters; ``time_zone`` must be ``None``;
        pathnames are stored in upper case, as HEC stores them. A rewritten block is
        written as a new copy at the end of the file and the old copy becomes dead space
        (crash safety): files grow under repeated updates (about 4 bytes per stored word,
        170 KB per rewrite of a monthly 1-minute block) and nothing here squeezes them.
        A rewrite drops a stored user header, as HEC does. A write refused in any block
        changes nothing.

    Returns
    -------
    dict
        ``blocks``: one dict per block (``pathname``, ``outcome`` = ``"added"``,
        ``"replaced"`` or ``"unchanged"``, or ``"deleted"`` for irregular blocks the
        window emptied, ``record_type``, ``number_data``, ``logical_number``);
        ``lock_method``; ``readers_undetected``.
    """
    if not isinstance(pathname, str):
        raise TypeError(f"pathname must be str, not {type(pathname).__name__}")
    sync = _sync_mode(sync)
    replace = _store_mode(mode)
    quality = _normalize_single_word_quality(quality)
    if replace and (
        _is_pattern(pathname)
        or _is_irregular(pathname)
        or notes is not None
        or _is_quality_words(quality)
    ):
        raise ValueError(
            'mode="replace" applies to regular-interval series without notes or multi-word '
            "quality; irregular series already replace the stored values inside the new "
            "time window, and patterns, notes and multi-word quality take only "
            'mode="merge"'
        )
    if not isinstance(allow_unconfirmed_dss6_irregular_pattern, bool):
        raise TypeError(
            "allow_unconfirmed_dss6_irregular_pattern must be True or False, not "
            f"{allow_unconfirmed_dss6_irregular_pattern!r}"
        )
    # P38: patterns, and multi-word quality or notes, take their own paths.
    if _is_pattern(pathname):
        if version not in (6, 7):
            _check_version(version)
        return _write_pattern(
            dss_file, pathname, values, start=start, times=times, units=units,
            data_type=data_type, quality=quality, notes=notes, time_zone=time_zone,
            precision=precision, value_type=value_type, raw=raw, version=version,
            allow_undetectable_readers=allow_undetectable_readers,
            time_granularity=time_granularity, sync=sync,
            allow_unconfirmed_dss6_irregular_pattern=allow_unconfirmed_dss6_irregular_pattern,
        )
    if notes is not None or _is_quality_words(quality):
        if version == 6:
            from .exceptions import DssUnsupportedRecordError

            raise DssUnsupportedRecordError(
                "DSS6 stores no notes and one quality word per value (zsrtsc6.f, zsitsi6.f; "
                "dss6.md §7.4)"
            )
        _check_version(version)
        return _write_variants(
            dss_file, pathname, values, start=start, times=times, units=units,
            data_type=data_type, quality=quality, notes=notes, time_zone=time_zone,
            precision=precision, value_type=value_type, raw=raw,
            allow_undetectable_readers=allow_undetectable_readers,
            time_granularity=time_granularity, sync=sync,
        )
    if version == 6:
        return _write_timeseries6(
            dss_file, pathname, values, start=start, times=times, units=units,
            data_type=data_type, quality=quality, time_zone=time_zone, precision=precision,
            value_type=value_type, raw=raw, time_granularity=time_granularity,
            allow_undetectable_readers=allow_undetectable_readers, sync=sync,
            replace=replace,
        )
    _check_version(version)
    if _is_irregular(pathname):
        return _write_irregular(
            dss_file,
            pathname,
            values,
            start=start,
            times=times,
            units=units,
            data_type=data_type,
            quality=quality,
            time_zone=time_zone,
            precision=precision,
            value_type=value_type,
            raw=raw,
            allow_undetectable_readers=allow_undetectable_readers,
            time_granularity=time_granularity, sync=sync,
        )
    if time_granularity is not None:
        raise ValueError("time_granularity applies to irregular (IR-) series only")
    if isinstance(values, pd.Series) and start is None and times is None:
        if isinstance(values.index, pd.DatetimeIndex):
            times = values.index
        values = values.to_numpy()
    vals = _values_array(values, value_type, raw)
    n = len(vals)
    if n == 0:
        raise ValueError("no values")
    if (start is None) == (times is None):
        raise ValueError("give exactly one of start= or times=")
    if times is not None:
        t = _times_array(times)
        if len(t) != n:
            raise ValueError(f"{len(t)} times for {n} values")
        start_s = _check_regular_times(_native.rts_value_times, pathname, t, vals)
    else:
        _refuse_tz(start, "start")
        start_s = to_hec_seconds(start)
    q = None
    if quality is not None:
        qa = np.asarray(quality)
        i32 = np.iinfo(np.int32)
        if qa.dtype.kind == "u" and qa.size and (qa > i32.max).any():
            # Before any signed cast: 2**64 - 1 would wrap to -1.
            raise ValueError("quality flags must fit in 32 bits")
        if qa.dtype.kind not in "iub":
            if qa.dtype.kind != "f" or not np.all(np.isfinite(qa)) or not np.all(qa == np.floor(qa)):
                raise ValueError("quality flags must be integers (no fractions, NaN or inf)")
        q = np.ascontiguousarray(qa, dtype=np.int64)
        if q.ndim != 1 or len(q) != n:
            raise ValueError("quality must be 1-D with one flag per value")
        if (q < np.iinfo(np.int32).min).any() or (q > np.iinfo(np.int32).max).any():
            raise ValueError("quality flags must fit in 32 bits")
        q = q.astype(np.int32)
    report = _native_write(
        "write_rts",
        str(Path(os.fspath(dss_file))),
        pathname,
        start_s,
        vals,
        units,
        data_type,
        q,
        time_zone,
        _precision(precision),
        bool(allow_undetectable_readers),
        sync=sync,
        **_held(),
        **_replace_kw(replace),
    )
    if report.get("readers_undetected"):
        warnings.warn(
            f"{dss_file}: this DSS file uses HEC's old lock scheme, which cannot show "
            "whether HEC software has it open; the write held the HEC write lock but was "
            "not checked against HEC readers (pass allow_undetectable_readers=False to "
            "refuse such files)",
            RuntimeWarning,
            stacklevel=2,
        )
    return dict(report)


# -- P21: irregular series ---------------------------------------------------------


def _check_regular_times(value_times, pathname: str, t: np.ndarray, vals: Any) -> int:
    """P76: the ``times=`` of a regular series must be where its values read back.

    ``value_times`` is ``_native.rts_value_times`` or ``rts6_value_times``: the stamps the
    stored record reads back at, from ``t[0]``. Reads trim leading missing values, which can
    move calendar stamps, so the stamps are taken for the values from the first one a read
    keeps (``first_valid``), and only those are compared. Raises ``ValueError`` (also from
    the native check, where HEC-DSS would store or read values at other times). Returns
    ``t[0]``.

    "Kept" uses the read path's own trim rule (HEC markers only, in the values' dtype), not
    :func:`missing_mask`: with ``raw=True`` a NaN is stored as NaN and a read keeps it, so
    it is a kept value here too. Counting it as missing would predict stamps for a later
    first value and could accept times that move finite values.
    Without ``raw`` NaN has already become a HEC marker, so no raw flag is needed.
    """
    from ._file import _trim_marker_mask

    n = len(t)
    valid = ~_trim_marker_mask(np.asarray(vals))
    first_valid = int(np.argmax(valid)) if valid.any() else n
    expected = value_times(pathname, int(t[0]), n, first_valid=first_valid)
    kept = t[first_valid:]
    bad = np.nonzero(np.asarray(expected) != kept)[0]
    if len(bad):
        i = int(bad[0]) + first_valid
        raise ValueError(
            f"times are not regular for {pathname!r}: value {i} is at "
            f"{_EPOCH + np.timedelta64(int(t[i]), 's')}, but HEC-DSS reads it back at "
            f"{_EPOCH + np.timedelta64(int(expected[i - first_valid]), 's')}"
        )
    return int(t[0])


def _is_irregular(pathname: str) -> bool:
    """True when the E part names an irregular block (``IR-...``, any case) or a
    pseudo-regular interval (``~1Day``)."""
    parts = pathname.split("/")
    return len(parts) == 8 and (parts[5].upper().startswith("IR-") or parts[5].startswith("~"))


def _is_pattern(pathname: str) -> bool:
    """True when the D part names a pattern record (``TS-...``, any case)."""
    parts = pathname.split("/")
    return len(parts) == 8 and parts[4].upper().startswith("TS-")


def _normalize_single_word_quality(quality: Any) -> Any:
    """Normalize a 2-D ``(n, 1)`` quality array to 1-D (single quality word per value)."""
    if quality is None:
        return None
    qa = np.asarray(quality)
    if qa.ndim == 2 and qa.shape[1] == 1:
        return qa.reshape(-1)
    return quality


def _is_quality_words(quality: Any) -> bool:
    return quality is not None and np.ndim(quality) == 2


def _word_matrix(a: Any, n: int, what: str) -> tuple:
    """An ``(n, k)`` integer array as flat int32 words and ``k``."""
    m = np.asarray(a)
    if m.ndim != 2 or m.shape[0] != n or m.shape[1] < 1:
        raise ValueError(f"{what} must have shape (n, k) with one row per value")
    if m.dtype.kind not in "iub":
        if m.dtype.kind != "f" or not np.all(np.isfinite(m)) or not np.all(m == np.floor(m)):
            raise ValueError(f"{what} must be integers (no fractions, NaN or inf)")
    i32 = np.iinfo(np.int32)
    if m.dtype.kind == "u" and m.size and (m > i32.max).any():
        raise ValueError(f"{what} must fit in 32 bits")
    w = m.astype(np.int64)
    if (w < i32.min).any() or (w > i32.max).any():
        raise ValueError(f"{what} must fit in 32 bits")
    return np.ascontiguousarray(w.reshape(-1), dtype=np.int32), int(m.shape[1])


def _warn_old_scheme(report: Dict[str, Any], dss_file: PathLike) -> None:
    if report.get("readers_undetected"):
        warnings.warn(
            f"{dss_file}: this DSS file uses HEC's old lock scheme, which cannot show "
            "whether HEC software has it open; the write held the HEC write lock but was "
            "not checked against HEC readers (pass allow_undetectable_readers=False to "
            "refuse such files)",
            RuntimeWarning,
            stacklevel=4,
        )


def _write_variants(
    dss_file: PathLike,
    pathname: str,
    values: Any,
    *,
    start: Any,
    times: Any,
    units: str,
    data_type: str,
    quality: Any,
    notes: Any,
    time_zone: Optional[str],
    precision: int,
    value_type: str,
    raw: bool,
    allow_undetectable_readers: bool,
    time_granularity: Optional[int],
    sync: Union[bool, str] = "end",
) -> Dict[str, Any]:
    """DSS7 write with multi-word quality or notes."""
    irregular = _is_irregular(pathname)
    if isinstance(values, pd.Series):
        if start is None and times is None and isinstance(values.index, pd.DatetimeIndex):
            times = values.index
        values = values.to_numpy()
    vals = _values_array(values, value_type, raw)
    n = len(vals)
    if n == 0:
        raise ValueError("no values")
    q = qes = None
    if quality is not None:
        if _is_quality_words(quality):
            q, qes = _word_matrix(quality, n, "quality")
        else:
            q, qes = _quality_array(quality, n), 1
    inotes = cnotes = None
    nes = 0
    if notes is not None:
        arr = None if isinstance(notes, (list, tuple)) and any(isinstance(x, (str, bytes)) for x in notes) else np.asarray(notes)
        if arr is not None and arr.dtype.kind in "iubf":
            if arr.ndim == 1:
                arr = arr.reshape(-1, 1)
            inotes, nes = _word_matrix(arr, n, "integer notes")
        else:
            seq_ = list(notes)
            if len(seq_) != n:
                raise ValueError(f"{len(seq_)} notes for {n} values")
            try:
                cnotes = [x if isinstance(x, bytes) else str(x).encode("latin-1") for x in seq_]
            except UnicodeEncodeError as e:
                raise ValueError(f"character notes must be Latin-1: {e}") from None
    path = str(Path(os.fspath(dss_file)))
    kw = dict(
        quality=q, quality_element_size=qes or 1, inotes=inotes, inote_element_size=nes,
        cnotes=cnotes, time_zone=time_zone, precision=_precision(precision),
        allow_undetectable_readers=bool(allow_undetectable_readers), sync=sync,
    )
    if irregular:
        if start is not None:
            raise ValueError("irregular (IR-) series take times= (one per value), not start=")
        if times is None:
            raise ValueError("irregular (IR-) series need times= (one per value)")
        t = np.ascontiguousarray(_times_array(times), dtype=np.int64)
        if t.ndim != 1 or len(t) != n:
            raise ValueError(f"{len(t)} times for {n} values")
        if time_granularity is not None:
            if isinstance(time_granularity, bool) or not isinstance(time_granularity, (int, np.integer)):
                raise ValueError("time_granularity must be an integer number of seconds")
            time_granularity = int(time_granularity)
        report = _native_write(
            "write_its_variants",
            path, pathname, t, vals, units, data_type, time_granularity=time_granularity, **kw,
            **_held(),
        )
    else:
        if time_granularity is not None:
            raise ValueError("time_granularity applies to irregular (IR-) series only")
        if (start is None) == (times is None):
            raise ValueError("give exactly one of start= or times=")
        if times is not None:
            t = _times_array(times)
            if len(t) != n:
                raise ValueError(f"{len(t)} times for {n} values")
            start_s = _check_regular_times(_native.rts_value_times, pathname, t, vals)
        else:
            _refuse_tz(start, "start")
            start_s = to_hec_seconds(start)
        report = _native_write(
            "write_rts_variants",
            path, pathname, start_s, vals, units, data_type, **kw, **_held()
        )
    _warn_old_scheme(report, dss_file)
    return dict(report)


def _write_pattern(
    dss_file: PathLike,
    pathname: str,
    values: Any,
    *,
    start: Any,
    times: Any,
    units: str,
    data_type: str,
    quality: Any,
    notes: Any,
    time_zone: Optional[str],
    precision: int,
    value_type: str,
    raw: bool,
    version: int,
    allow_undetectable_readers: bool,
    time_granularity: Optional[int],
    sync: Union[bool, str] = "end",
    allow_unconfirmed_dss6_irregular_pattern: bool = False,
) -> Dict[str, Any]:
    """One pattern record (``ztsStorePattern``, ``zsrtpa6``, ``zsitsi6``)."""
    if quality is not None or notes is not None:
        raise ValueError(
            "HEC stores no quality or notes in a pattern record (ztsStorePattern); pass neither"
        )
    irregular = _is_irregular(pathname)
    if pathname.split("/")[5].startswith("~"):
        raise ValueError("a pattern E part is a regular or IR- interval, not pseudo-regular")
    if isinstance(values, pd.Series):
        if times is None and start is None and isinstance(values.index, pd.DatetimeIndex):
            times = values.index
        values = values.to_numpy()
    if version == 6:
        vals = _values_array(values, value_type if value_type != "auto" else "float", True)
        if not raw:
            vals[np.isnan(vals)] = vals.dtype.type(HEC_MISSING_DSS6)
    else:
        vals = _values_array(values, value_type, raw)
    n = len(vals)
    if n == 0:
        raise ValueError("no values")
    t = None
    if irregular:
        if start is not None:
            raise ValueError("an irregular pattern takes times= (one per value), not start=")
        if times is None:
            raise ValueError("an irregular pattern needs times= (one per value)")
        t = np.ascontiguousarray(_times_array(times), dtype=np.int64)
        if t.ndim != 1 or len(t) != n:
            raise ValueError(f"{len(t)} times for {n} values")
    else:
        if time_granularity is not None:
            raise ValueError("time_granularity applies to irregular patterns only")
        # P25: the first value of a regular pattern is at 01JAN3000 00:00; nothing else
        # can be stored, so any other time would be lost silently.
        if start is not None and times is not None:
            raise ValueError("give at most one of start= or times=")
        origin = to_hec_seconds("01JAN3000 0000")
        if start is not None:
            _refuse_tz(start, "start")
            if to_hec_seconds(start) != origin:
                raise ValueError(
                    "a regular pattern is positional: its first value is at 01JAN3000 00:00"
                    "; pass no start="
                )
        if times is not None:
            given = _times_array(times)
            if len(given) != n or int(given[0]) != origin:
                raise ValueError(
                    "a regular pattern is positional: times= must be the reader's, one per "
                    "value from 01JAN3000 00:00; pass no times="
                )
            if (np.diff(given) <= 0).any():
                raise ValueError("pattern times must be strictly ascending")
    prec = _precision(precision)
    report = _native_write(
        "write_pattern",
        str(Path(os.fspath(dss_file))), pathname, vals, units, data_type, times=t,
        time_zone=time_zone, precision=prec, time_granularity=time_granularity,
        version=int(version), allow_undetectable_readers=bool(allow_undetectable_readers),
        sync=sync,
        allow_unconfirmed_dss6_irregular_pattern=bool(allow_unconfirmed_dss6_irregular_pattern),
        **_held(),
    )
    _warn_old_scheme(report, dss_file)
    return dict(report)


def _quality_array(quality: Any, n: int) -> Optional[np.ndarray]:
    if quality is None:
        return None
    qa = np.asarray(quality)
    i32 = np.iinfo(np.int32)
    if qa.dtype.kind == "u" and qa.size and (qa > i32.max).any():
        raise ValueError("quality flags must fit in 32 bits")
    if qa.dtype.kind not in "iub":
        if qa.dtype.kind != "f" or not np.all(np.isfinite(qa)) or not np.all(qa == np.floor(qa)):
            raise ValueError("quality flags must be integers (no fractions, NaN or inf)")
    q = np.ascontiguousarray(qa, dtype=np.int64)
    if q.ndim != 1 or len(q) != n:
        raise ValueError("quality must be 1-D with one flag per value")
    if (q < i32.min).any() or (q > i32.max).any():
        raise ValueError("quality flags must fit in 32 bits")
    return q.astype(np.int32)


def _write_irregular(
    dss_file: PathLike,
    pathname: str,
    values: Any,
    *,
    start: Any,
    times: Any,
    units: str,
    data_type: str,
    quality: Any,
    time_zone: Optional[str],
    precision: int,
    value_type: str,
    raw: bool,
    allow_undetectable_readers: bool,
    time_granularity: Optional[int],
    sync: Union[bool, str] = "end",
) -> Dict[str, Any]:
    if start is not None:
        raise ValueError("irregular (IR-) series take times= (one per value), not start=")
    if isinstance(values, pd.Series) and times is None:
        if isinstance(values.index, pd.DatetimeIndex):
            times = values.index
        values = values.to_numpy()
    if times is None:
        raise ValueError("irregular (IR-) series need times= (one per value)")
    vals = _values_array(values, value_type, raw)
    n = len(vals)
    if n == 0:
        raise ValueError("no values")
    t = np.ascontiguousarray(_times_array(times), dtype=np.int64)
    if t.ndim != 1 or len(t) != n:
        raise ValueError(f"{len(t)} times for {n} values")
    q = _quality_array(quality, n)
    if time_granularity is not None:
        if isinstance(time_granularity, bool) or not isinstance(
            time_granularity, (int, np.integer)
        ):
            raise ValueError("time_granularity must be an integer number of seconds")
        time_granularity = int(time_granularity)
    report = _native_write(
        "write_its",
        str(Path(os.fspath(dss_file))),
        pathname,
        t,
        vals,
        units,
        data_type,
        q,
        time_zone,
        _precision(precision),
        time_granularity,
        bool(allow_undetectable_readers),
        sync=sync,
        **_held(),
    )
    if report.get("readers_undetected"):
        warnings.warn(
            f"{dss_file}: this DSS file uses HEC's old lock scheme, which cannot show "
            "whether HEC software has it open; the write held the HEC write lock but was "
            "not checked against HEC readers (pass allow_undetectable_readers=False to "
            "refuse such files)",
            RuntimeWarning,
            stacklevel=3,
        )
    return dict(report)


# =====================================================================================
# P22: DSS6 time-series writer (``dss_core::dss6::write``).
# =====================================================================================

#: HEC's DSS6 missing value (dss6.md section 7.4): ``NaN`` is stored as this on DSS6
#: files unless ``raw=True``. DSS6 readers (HEC-RAS 4.x-5.x, ``ZRRTSI6``) recognise
#: -901 and -902, not -FLT_MAX.
HEC_MISSING_DSS6 = -901.0


def _create6(path: PathLike, sync: str = "end") -> Path:
    p = Path(os.fspath(path))
    _native.create_dss6(str(p), sync=sync)
    return p


def _write_timeseries6(
    dss_file: PathLike,
    pathname: str,
    values: Any,
    *,
    start: Optional[TimeLike],
    times: Any,
    units: str,
    data_type: str,
    quality: Any,
    time_zone: Optional[str],
    precision: int,
    value_type: str,
    raw: bool,
    allow_undetectable_readers: bool,
    time_granularity: Optional[int] = None,
    sync: Union[bool, str] = "end",
    replace: bool = False,
) -> Dict[str, Any]:
    """DSS6 branch of :func:`write_timeseries`. Uses the shared helpers of
    the DSS7 writers (``_values_array``, ``_times_array`` with its numeric-time and NaT
    refusals, ``_quality_array``, ``_precision``, ``_is_irregular``)."""
    if time_granularity is not None:
        raise ValueError("time_granularity is not written to DSS6 files (DSS6 stores minutes)")
    irregular = _is_irregular(pathname)
    if isinstance(values, pd.Series) and start is None and times is None:
        if isinstance(values.index, pd.DatetimeIndex):
            times = values.index
        values = values.to_numpy()
    vals = _values_array(values, value_type, True)
    if not raw:
        if np.isinf(vals).any():
            i = int(np.nonzero(np.isinf(vals))[0][0])
            raise ValueError(
                f"value {i} is infinite; HEC has no infinity convention (pass raw=True to store "
                "the bits as given)"
            )
        vals[np.isnan(vals)] = vals.dtype.type(HEC_MISSING_DSS6)
    n = len(vals)
    if n == 0:
        raise ValueError("no values")
    if time_zone is not None:
        raise ValueError("time_zone is not written to DSS6 files; pass time_zone=None")
    prec = _precision(precision)
    q = _quality_array(quality, n)
    path = str(Path(os.fspath(dss_file)))
    if irregular:
        if start is not None:
            raise ValueError("irregular (IR-) series take times= (one per value), not start=")
        if times is None:
            raise ValueError("irregular (IR-) series need times= (one per value)")
        t = np.ascontiguousarray(_times_array(times), dtype=np.int64)
        if t.ndim != 1 or len(t) != n:
            raise ValueError(f"{len(t)} times for {n} values")
        report = _native_write(
            "write_its6",
            path, pathname, t, vals, units, data_type, q, "replace",
            bool(allow_undetectable_readers), sync=sync,
            **_held(),
        )
    else:
        if (start is None) == (times is None):
            raise ValueError("give exactly one of start= or times=")
        if times is not None:
            t = _times_array(times)
            if len(t) != n:
                raise ValueError(f"{len(t)} times for {n} values")
            start_s = _check_regular_times(_native.rts6_value_times, pathname, t, vals)
        else:
            _refuse_tz(start, "start")
            start_s = to_hec_seconds(start)
        report = _native_write(
            "write_rts6",
            path, pathname, start_s, vals, units, data_type, q, None, prec,
            bool(allow_undetectable_readers), sync=sync,
            **_held(),
            **_replace_kw(replace),
        )
    # DSS6 files before 6-M (and so every file whose readers cannot be detected, before
    # 6-K) are refused, so report["readers_undetected"] is always False here.
    return dict(report)


__all__ += ["HEC_MISSING_DSS6"]
