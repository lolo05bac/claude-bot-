"""
scripts/backfill_returns.py — fills forward-return columns on signal_tracker.csv

Run this as a nightly cron (or manually weekly). It reads every row in
data/signal_tracker.csv, and for any row where the horizon has elapsed
and the column is still blank, it fetches closing prices from yfinance
and computes returns (including alpha vs SPY on the 21-day horizon).

Usage:
    python3 scripts/backfill_returns.py
    python3 scripts/backfill_returns.py --lookback-days 180
    python3 scripts/backfill_returns.py --dry-run
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd  # type: ignore
import yfinance as yf  # type: ignore

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.v5.tracker import DEFAULT_PATH, V5_COLUMNS, ensure_header  # noqa: E402


HORIZONS = {1: ("price_t1", "ret_1d"),
            5: ("price_t5", "ret_5d"),
            21: ("price_t21", "ret_21d"),
            63: ("price_t63", "ret_63d")}


def _closest_close(prices: pd.Series, target: date) -> float | None:
    """Closest trading day's close on or after `target`. None if none available."""
    if prices.empty:
        return None
    s = prices.dropna()
    if s.empty:
        return None
    # Index is DatetimeIndex
    try:
        s.index = s.index.tz_localize(None)
    except Exception:
        pass
    ts = pd.Timestamp(target)
    after = s[s.index >= ts]
    if not after.empty:
        return float(after.iloc[0])
    return None


def _load_prices(ticker: str, start: date, end: date) -> pd.Series:
    try:
        df = yf.download(ticker, start=start.isoformat(),
                         end=(end + timedelta(days=2)).isoformat(),
                         progress=False, auto_adjust=True)
    except Exception:
        return pd.Series(dtype=float)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    # yfinance may return MultiIndex columns when given a list; we pass a string
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    return df["Close"] if "Close" in df.columns else pd.Series(dtype=float)


def backfill(path: Path, lookback_days: int = 120, dry_run: bool = False) -> dict[str, int]:
    ensure_header(path)
    # Force forward-return cols + last_backfill to object dtype so we can
    # freely mix numbers, blanks, and ISO-date strings without pandas upcasting.
    future_cols = V5_COLUMNS[10:]
    df = pd.read_csv(path, dtype={c: object for c in future_cols})
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    for col in future_cols:
        if col not in df.columns:
            df[col] = ""
        else:
            df[col] = df[col].astype(object)

    today = date.today()
    cutoff = today - timedelta(days=lookback_days)
    stats = {"rows_examined": 0, "rows_updated": 0, "values_filled": 0}

    # Cache SPY once
    earliest = df[df["date"] >= pd.Timestamp(cutoff)]["date"].min()
    if pd.isna(earliest):
        return stats
    spy = _load_prices("SPY", earliest.date(), today + timedelta(days=1))

    # Iterate per ticker: one download per ticker is cheaper than per row
    grouped = df[df["date"] >= pd.Timestamp(cutoff)].groupby("ticker")
    for ticker, rows in grouped:
        earliest_row = rows["date"].min().date()
        prices = _load_prices(ticker, earliest_row, today + timedelta(days=1))
        if prices.empty:
            continue

        for idx, r in rows.iterrows():
            stats["rows_examined"] += 1
            base_date = r["date"].date()
            try:
                base_price = float(r["price"])
            except (ValueError, TypeError):
                continue
            if base_price <= 0:
                continue
            row_updated = False
            for hdays, (pcol, rcol) in HORIZONS.items():
                target = base_date + timedelta(days=hdays)
                if target > today:
                    continue
                existing = df.at[idx, pcol]
                if pd.notna(existing) and str(existing).strip() not in ("", "nan"):
                    continue
                close = _closest_close(prices, target)
                if close is None:
                    continue
                df.at[idx, pcol] = round(close, 4)
                df.at[idx, rcol] = round((close - base_price) / base_price, 6)
                stats["values_filled"] += 1
                row_updated = True

            # Alpha vs SPY at 21d
            if (pd.isna(df.at[idx, "alpha_21d"]) or
                str(df.at[idx, "alpha_21d"]).strip() in ("", "nan")):
                ret21 = df.at[idx, "ret_21d"]
                if ret21 != "" and not pd.isna(ret21):
                    spy_t0 = _closest_close(spy, base_date)
                    spy_t21 = _closest_close(spy, base_date + timedelta(days=21))
                    if spy_t0 and spy_t21 and spy_t0 > 0:
                        spy_r = (spy_t21 - spy_t0) / spy_t0
                        df.at[idx, "spy_ret_21d"] = round(spy_r, 6)
                        df.at[idx, "alpha_21d"] = round(float(ret21) - spy_r, 6)
                        stats["values_filled"] += 2

            if row_updated:
                df.at[idx, "last_backfill"] = today.isoformat()
                stats["rows_updated"] += 1

    if dry_run:
        print(f"[dry-run] Would update {stats['rows_updated']} rows "
              f"({stats['values_filled']} cell writes)")
    else:
        df = df[V5_COLUMNS]  # preserve column order
        df["date"] = df["date"].dt.strftime("%Y-%m-%d")
        df.to_csv(path, index=False)
    return stats


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--path", default=str(DEFAULT_PATH),
                   help="signal_tracker.csv path")
    p.add_argument("--lookback-days", type=int, default=120,
                   help="Only consider rows newer than this many days")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    print(f"Backfilling returns in {args.path} (lookback={args.lookback_days}d)...")
    stats = backfill(Path(args.path), args.lookback_days, args.dry_run)
    print(f"  rows_examined = {stats['rows_examined']}")
    print(f"  rows_updated  = {stats['rows_updated']}")
    print(f"  values_filled = {stats['values_filled']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
