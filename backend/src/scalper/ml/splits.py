"""Chronological train / validation / test splits with label-horizon purging and embargo.

Why purging + embargo are required:
A sample at bar ``t`` depends on future bars ``t + 1 .. event_end_idx`` for its triple-barrier
label. Standard chronological slicing leaks validation/test prices into the last ``H`` training
labels. Purging drops any sample whose ``event_end_idx`` crosses into the next split, and
embargo skips ``embargo_bars`` after each split boundary to break indicator autocorrelation.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import numpy.typing as npt


@dataclass(frozen=True, slots=True)
class PurgedSplit:
    train_idx: npt.NDArray[np.int64]
    val_idx: npt.NDArray[np.int64]
    test_idx: npt.NDArray[np.int64]
    val_boundary_bar: int
    test_boundary_bar: int
    embargo_bars: int
    purged_train_samples: int
    purged_val_samples: int
    train_start: datetime
    train_end: datetime
    val_start: datetime
    val_end: datetime
    test_start: datetime
    test_end: datetime


def purged_chronological_split(
    bar_indices: Sequence[int],
    event_end_indices: Sequence[int],
    timestamps: Sequence[datetime],
    *,
    train_frac: float = 0.60,
    val_frac: float = 0.20,
    embargo_bars: int = 15,
) -> PurgedSplit:
    if not (0.2 <= train_frac < 0.9 and 0.05 <= val_frac < 0.5 and train_frac + val_frac < 0.95):
        raise ValueError("invalid train_frac / val_frac split proportions")
    if embargo_bars < 0:
        raise ValueError("embargo_bars must be non-negative")
    n = len(bar_indices)
    if n != len(event_end_indices) or n != len(timestamps):
        raise ValueError("bar_indices, event_end_indices, and timestamps must have equal length")
    if n < 30:
        raise ValueError(f"need at least 30 labeled samples for purged split, got {n}")

    for i in range(1, n):
        if bar_indices[i] <= bar_indices[i - 1]:
            raise ValueError("samples must be strictly ordered by ascending bar_idx")

    # Anchor split boundaries on sample quantiles in chronological order.
    val_cut_sample = int(n * train_frac)
    test_cut_sample = int(n * (train_frac + val_frac))
    val_boundary_bar = bar_indices[val_cut_sample]
    test_boundary_bar = bar_indices[test_cut_sample]

    train_list: list[int] = []
    val_list: list[int] = []
    test_list: list[int] = []
    purged_train = 0
    purged_val = 0

    val_first_allowed = val_boundary_bar + embargo_bars
    test_first_allowed = test_boundary_bar + embargo_bars

    for i in range(n):
        b = bar_indices[i]
        ev_end = event_end_indices[i]
        if b < val_boundary_bar:
            if ev_end < val_boundary_bar:
                train_list.append(i)
            else:
                purged_train += 1
        elif val_first_allowed <= b < test_boundary_bar:
            if ev_end < test_boundary_bar:
                val_list.append(i)
            else:
                purged_val += 1
        elif b >= test_first_allowed:
            test_list.append(i)

    if not train_list or not val_list or not test_list:
        raise ValueError(
            f"purged split left an empty fold (train={len(train_list)}, "
            f"val={len(val_list)}, test={len(test_list)}); provide a longer candle window"
        )

    return PurgedSplit(
        train_idx=np.asarray(train_list, dtype=np.int64),
        val_idx=np.asarray(val_list, dtype=np.int64),
        test_idx=np.asarray(test_list, dtype=np.int64),
        val_boundary_bar=val_boundary_bar,
        test_boundary_bar=test_boundary_bar,
        embargo_bars=embargo_bars,
        purged_train_samples=purged_train,
        purged_val_samples=purged_val,
        train_start=timestamps[train_list[0]],
        train_end=timestamps[train_list[-1]],
        val_start=timestamps[val_list[0]],
        val_end=timestamps[val_list[-1]],
        test_start=timestamps[test_list[0]],
        test_end=timestamps[test_list[-1]],
    )
