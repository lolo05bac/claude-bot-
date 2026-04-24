"""
src/v5/insider.py — Workstream A

Wraps the existing `edgar_form4.EdgarForm4Scanner` so the v5 pipeline gets
insider-buying signals from REAL SEC Form 4 filings with dollar magnitude,
10b5-1 awareness, and CEO/CFO detection — not from LLM keyword matches.

Public API:
    build_insider_index(days, min_value, cache_dir) -> dict[ticker, dict]
    score_insider(ticker, index, cfg) -> (score_delta, tags)
    is_10b5_1_heavy(ticker, index) -> bool
    load_config(path) -> dict
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import yaml  # type: ignore

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from edgar_form4 import EdgarForm4Scanner  # noqa: E402


CONFIG_PATH_DEFAULT = _PROJECT_ROOT / "config" / "signals.yaml"
CACHE_DIR_DEFAULT = _PROJECT_ROOT / "data" / "cache"


def load_config(path: Path | str = CONFIG_PATH_DEFAULT) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def _cache_path(cache_dir: Path, days: int) -> Path:
    stamp = date.today().isoformat().replace("-", "")
    return cache_dir / f"insider_index_{stamp}_{days}d.json"


def build_insider_index(
    days: int = 30,
    min_value: int = 50_000,
    cache_dir: Path | str = CACHE_DIR_DEFAULT,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """Run EdgarForm4Scanner once, return aggregate per ticker. Day-cached."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = _cache_path(cache_dir, days)

    if cache_file.exists() and not force_refresh:
        with open(cache_file) as f:
            return json.load(f)

    scanner = EdgarForm4Scanner(min_value=min_value)
    purchases, agg = scanner.scan_recent(days=days)

    index: dict[str, dict[str, Any]] = {}
    for entry in agg:
        if entry["total_value"] < min_value:
            continue
        tk = entry["ticker"]
        entry_purchases = entry["purchases"]
        planned_value = sum(p["total_value"] for p in entry_purchases if p.get("is_10b5_1"))
        planned_share = planned_value / entry["total_value"] if entry["total_value"] else 0.0

        if entry["total_value"] >= scanner.VERY_STRONG_PURCHASE_VALUE:
            tier = "very_strong"
        elif entry["total_value"] >= scanner.STRONG_PURCHASE_VALUE:
            tier = "strong"
        else:
            tier = "moderate"

        top_buyers = sorted(
            ({"name": p["insider_name"], "title": p["title"],
              "total": p["total_value"], "is_10b5_1": p.get("is_10b5_1", False)}
             for p in entry_purchases),
            key=lambda x: x["total"], reverse=True,
        )[:3]

        index[tk] = {
            "total_value": round(entry["total_value"], 2),
            "n_insiders": entry["n_insiders"],
            "n_transactions": entry["n_transactions"],
            "has_ceo_cfo": entry["has_ceo_cfo_buy"],
            "max_single": round(entry["max_single_purchase"], 2),
            "signal": tier,
            "planned_share": round(planned_share, 3),
            "top_buyers": top_buyers,
        }

    with open(cache_file, "w") as f:
        json.dump(index, f, indent=2, default=str)

    return index


def is_10b5_1_heavy(ticker: str, index: dict[str, dict]) -> bool:
    rec = index.get(ticker)
    return bool(rec and rec.get("planned_share", 0.0) > 0.5)


def score_insider(
    ticker: str,
    index: dict[str, dict],
    cfg: dict,
) -> tuple[int, list[str]]:
    rec = index.get(ticker)
    if not rec:
        return 0, []

    insider_cfg = cfg.get("insider", {})
    scores = insider_cfg.get("scores", {})

    tier = rec["signal"]
    if rec.get("has_ceo_cfo"):
        tier = {"moderate": "strong", "strong": "very_strong",
                "very_strong": "exceptional"}.get(tier, tier)

    score = scores.get(tier, 0)
    tags: list[str] = [f"INSIDER_BUY_{tier.upper()}"]

    if rec["n_insiders"] >= 2:
        score += insider_cfg.get("cluster_bonus", 0)
        tags.append("INSIDER_CLUSTER")

    if rec.get("has_ceo_cfo"):
        score += insider_cfg.get("ceo_cfo_bonus", 0)
        tags.append("C_SUITE_BUY")

    if is_10b5_1_heavy(ticker, index):
        score += insider_cfg.get("planned_10b5_penalty", 0)
        tags.append("MOSTLY_10B5_1")

    return score, tags


def _format_dollars(v: float) -> str:
    if v >= 1_000_000:
        return f"${v/1_000_000:.1f}M"
    if v >= 1_000:
        return f"${v/1_000:.0f}K"
    return f"${v:.0f}"


def _cli() -> int:
    p = argparse.ArgumentParser(description="Alpha Hunter v5 — insider index CLI")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--min", type=int, default=50_000, dest="min_value")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--dump", nargs="*", default=None)
    args = p.parse_args()

    cfg = load_config()
    index = build_insider_index(days=args.days, min_value=args.min_value,
                                force_refresh=args.refresh)

    tickers = args.dump if args.dump else sorted(index.keys())
    print(f"\n  v5 INSIDER INDEX — {len(index)} tickers (>${args.min_value:,}, last {args.days}d)")
    print(f"  {'-'*96}")
    for tk in tickers:
        rec = index.get(tk.upper())
        if not rec:
            if args.dump:
                print(f"  {tk.upper():<8} (no insider buying above threshold)")
            continue
        delta, tags = score_insider(tk.upper(), index, cfg)
        print(f"  {tk.upper():<8} {rec['signal']:<12} {_format_dollars(rec['total_value']):>10} "
              f"{rec['n_insiders']:>3d}ins {_format_dollars(rec['max_single']):>10} max "
              f"{rec['planned_share']*100:>3.0f}%plan "
              f"{'C-suite' if rec['has_ceo_cfo'] else '       '}  "
              f"+{delta:>2}  [{', '.join(tags)}]")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
