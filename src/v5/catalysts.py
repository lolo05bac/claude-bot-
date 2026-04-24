"""
src/v5/catalysts.py — Workstream C

Forward-looking catalyst calendar. Uses yfinance (free) to get upcoming
earnings dates, dividend dates, and prior earnings surprise. Scores the
result so the Catalyst Specialist agent isn't blind to scheduled events.

Public API:
    get_earnings_window(ticker) -> dict
    get_scheduled_catalysts(ticker) -> list[dict]
    score_catalyst_calendar(cat, cfg) -> (score, tags)

Notes:
- yfinance APIs are flaky. Every call is wrapped to return a safe default.
- `.calendar` sometimes returns a DataFrame, sometimes a dict — handled below.
- FDA PDUFA lookups intentionally stubbed (requires openfda integration).
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yfinance as yf  # type: ignore

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.v5.insider import load_config  # noqa: E402


def _as_date(v: Any) -> date | None:
    """Best-effort coerce anything yfinance might return to a datetime.date."""
    if v is None:
        return None
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    if isinstance(v, datetime):
        return v.date()
    if hasattr(v, "to_pydatetime"):
        try:
            return v.to_pydatetime().date()
        except Exception:
            pass
    if isinstance(v, str):
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(v[:19], fmt).date()
            except ValueError:
                continue
    # List-ish: first element
    if isinstance(v, (list, tuple)) and v:
        return _as_date(v[0])
    return None


def get_earnings_window(ticker: str) -> dict[str, Any]:
    """
    Return info about the next earnings date and prior-quarter surprise.
    All fields optional — populated only when yfinance returns data.
    """
    out: dict[str, Any] = {
        "ticker": ticker,
        "next_earnings": None,
        "days_until_earnings": None,
        "prior_surprise_pct": None,
        "source": None,
    }
    t = yf.Ticker(ticker)

    # Prefer structured `.get_earnings_dates` when available
    try:
        df = t.get_earnings_dates(limit=8)
    except Exception:
        df = None
    if df is not None and not getattr(df, "empty", True):
        today = date.today()
        future = [idx for idx in df.index if _as_date(idx) and _as_date(idx) >= today]
        if future:
            nxt = min(future, key=lambda i: _as_date(i))  # type: ignore[arg-type]
            nxt_date = _as_date(nxt)
            if nxt_date:
                out["next_earnings"] = nxt_date.isoformat()
                out["days_until_earnings"] = (nxt_date - today).days
                out["source"] = "get_earnings_dates"
        # Prior-quarter surprise — most recent past row with a reported EPS
        past_rows = df[[_as_date(i) is not None and _as_date(i) < date.today() for i in df.index]]
        if not past_rows.empty:
            try:
                row = past_rows.iloc[0]
                surprise_col = next((c for c in past_rows.columns if "Surprise" in c), None)
                if surprise_col and row[surprise_col] is not None:
                    out["prior_surprise_pct"] = float(row[surprise_col])
            except Exception:
                pass

    # Fallback: `.calendar` — newer yfinance returns a dict
    if out["next_earnings"] is None:
        try:
            cal = t.calendar
        except Exception:
            cal = None
        if isinstance(cal, dict):
            ed = cal.get("Earnings Date")
            nxt_date = _as_date(ed)
            if nxt_date and nxt_date >= date.today():
                out["next_earnings"] = nxt_date.isoformat()
                out["days_until_earnings"] = (nxt_date - date.today()).days
                out["source"] = "calendar_dict"
        elif cal is not None and hasattr(cal, "iloc"):
            try:
                ed = cal.loc["Earnings Date"].iloc[0] if "Earnings Date" in cal.index else None
                nxt_date = _as_date(ed)
                if nxt_date and nxt_date >= date.today():
                    out["next_earnings"] = nxt_date.isoformat()
                    out["days_until_earnings"] = (nxt_date - date.today()).days
                    out["source"] = "calendar_df"
            except Exception:
                pass

    return out


def get_scheduled_catalysts(ticker: str) -> list[dict[str, Any]]:
    """
    Return a list of upcoming scheduled events. Today: earnings + ex-dividend.
    FDA/PDUFA lookup is a TODO — wire openfda later.
    """
    events: list[dict[str, Any]] = []
    window = get_earnings_window(ticker)
    if window["next_earnings"]:
        events.append({
            "type": "earnings",
            "date": window["next_earnings"],
            "days_until": window["days_until_earnings"],
            "certainty": "scheduled",
        })

    # Ex-dividend, if announced
    try:
        cal = yf.Ticker(ticker).calendar
    except Exception:
        cal = None
    ex_div = None
    if isinstance(cal, dict):
        ex_div = _as_date(cal.get("Ex-Dividend Date"))
    if ex_div and ex_div >= date.today():
        events.append({
            "type": "ex_dividend",
            "date": ex_div.isoformat(),
            "days_until": (ex_div - date.today()).days,
            "certainty": "scheduled",
        })

    return events


def score_catalyst_calendar(
    cat: dict[str, Any], cfg: dict
) -> tuple[int, list[str]]:
    """
    Turn the catalyst window into a score delta + tags.

    Rules (tunable in signals.yaml):
    - Earnings in [lo, hi] days  -> +EARNINGS_SOON
    - Earnings inside `binary`   -> -EARNINGS_BINARY_RISK (too close to hold new buys)
    - No earnings info at all    -> no change
    """
    score = 0
    tags: list[str] = []
    cc = cfg.get("catalyst", {})
    days = cat.get("days_until_earnings")

    if days is None:
        return 0, []

    lo, hi = cc.get("earnings_soon_days", [5, 21])
    if lo <= days <= hi:
        score += cc.get("earnings_soon_score", 0)
        tags.append("EARNINGS_SOON")

    binary = cc.get("earnings_binary_days", 5)
    if days < binary:
        score += cc.get("earnings_binary_score", 0)
        tags.append("EARNINGS_BINARY_RISK")

    # Positive prior-quarter surprise is a mild tailwind
    surprise = cat.get("prior_surprise_pct")
    if surprise is not None and surprise > 10:
        score += 1
        tags.append("PRIOR_EARNINGS_BEAT")

    return score, tags


def _cli() -> int:
    p = argparse.ArgumentParser(description="v5 catalyst calendar CLI")
    p.add_argument("tickers", nargs="+")
    args = p.parse_args()

    cfg = load_config()
    print(f"\n  {'Ticker':<8} {'Next Earnings':<14} {'Days':>5} "
          f"{'Prior Surprise':>15}  Score / Tags")
    print(f"  {'-'*80}")
    for tk in args.tickers:
        w = get_earnings_window(tk)
        score, tags = score_catalyst_calendar(w, cfg)
        ne = w["next_earnings"] or "n/a"
        du = w["days_until_earnings"]
        du_s = f"{du:>5d}" if du is not None else "   —"
        sur = w["prior_surprise_pct"]
        sur_s = f"{sur:>14.1f}%" if sur is not None else "             —"
        print(f"  {tk.upper():<8} {ne:<14} {du_s} {sur_s}  {score:+d}  [{', '.join(tags)}]")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
