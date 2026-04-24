"""
src/v5/tracker.py — Workstream E

Extends data/signal_tracker.csv with forward-return columns so we can
measure which tags and agents actually predict alpha. Backward-compatible:
old rows remain readable; new columns are simply blank until backfilled.

Public API:
    V5_COLUMNS                     canonical column order
    ensure_header(path)            migrates legacy file in place
    log_signal_v5(row, path)       append one row (future cols blank)
    rolling_hitrate(tag, ...)      aggregate stats over matured rows
    load_df(path)                  pandas DataFrame with proper dtypes
"""

from __future__ import annotations

import csv
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd  # type: ignore


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = _PROJECT_ROOT / "data" / "signal_tracker.csv"


# Canonical v5 column order. First 10 match the existing v4 file.
V5_COLUMNS: list[str] = [
    "date", "ticker", "price", "consensus", "conviction",
    "disagreement", "target", "upside", "key_tags", "market_cap",
    # v5 forward-return extension:
    "price_t1", "price_t5", "price_t21", "price_t63",
    "ret_1d", "ret_5d", "ret_21d", "ret_63d",
    "spy_ret_21d", "alpha_21d",
    "last_backfill",
]

_LEGACY_COLUMNS: list[str] = V5_COLUMNS[:10]


def ensure_header(path: Path | str = DEFAULT_PATH) -> None:
    """
    Make sure the CSV has all V5 columns. If the file is already v5 -> noop.
    If it's the legacy 10-column format -> rewrite header in place, keep data,
    leave new columns blank. If the file doesn't exist -> create with header.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if not path.exists():
        with open(path, "w", newline="") as f:
            csv.writer(f).writerow(V5_COLUMNS)
        return

    with open(path) as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            header = []
        rows = list(reader)

    if header == V5_COLUMNS:
        return

    # Migrate: map whatever old columns we recognize into the v5 order
    idx_map = {col: header.index(col) for col in header if col in V5_COLUMNS}
    new_rows = []
    for r in rows:
        new_row = []
        for col in V5_COLUMNS:
            i = idx_map.get(col)
            new_row.append(r[i] if i is not None and i < len(r) else "")
        new_rows.append(new_row)

    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(V5_COLUMNS)
        w.writerows(new_rows)


def log_signal_v5(
    row: dict[str, Any], path: Path | str = DEFAULT_PATH
) -> None:
    """
    Append one signal row. Forward-return cols stay blank; backfill_returns
    populates them later.
    """
    path = Path(path)
    ensure_header(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        w.writerow([row.get(c, "") for c in V5_COLUMNS])


def load_df(path: Path | str = DEFAULT_PATH) -> pd.DataFrame:
    """Return signal_tracker as a DataFrame with `date` parsed."""
    path = Path(path)
    ensure_header(path)
    df = pd.read_csv(path)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return df


def rolling_hitrate(
    tag: str,
    horizon: str = "ret_21d",
    threshold: float = 0.0,
    path: Path | str = DEFAULT_PATH,
) -> dict[str, float]:
    """
    Hit rate of signals carrying `tag` using forward return `horizon`.
    Returns {n, mean_ret, hit_rate}. Ignores rows not yet matured.
    """
    df = load_df(path)
    if horizon not in df.columns or "key_tags" not in df.columns:
        return {"n": 0, "mean_ret": float("nan"), "hit_rate": float("nan")}

    matched = df[df["key_tags"].fillna("").str.contains(tag, regex=False)]
    matured = matched[pd.to_numeric(matched[horizon], errors="coerce").notna()]
    if matured.empty:
        return {"n": 0, "mean_ret": float("nan"), "hit_rate": float("nan")}

    rets = pd.to_numeric(matured[horizon], errors="coerce")
    return {
        "n": int(len(rets)),
        "mean_ret": float(rets.mean()),
        "hit_rate": float((rets > threshold).mean()),
    }
