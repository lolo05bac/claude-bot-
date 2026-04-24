"""
src/v5/attribution.py — Workstream F

Records each agent's individual vote per stock to data/agent_votes.csv,
then (once signal_tracker.csv has matured forward returns from the
backfill script) joins the two to compute per-agent hit rate.

Public API:
    log_agent_votes(swarm_results, path=...)
    compute_agent_hitrate(agent, horizon="ret_21d") -> dict
    propose_weight_update(cfg) -> dict   # no writes; human edits yaml
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd  # type: ignore

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.v5.insider import load_config  # noqa: E402
from src.v5.tracker import DEFAULT_PATH as TRACKER_PATH  # noqa: E402

AGENT_VOTES_PATH = _PROJECT_ROOT / "data" / "agent_votes.csv"

COLUMNS = ["date", "ticker", "agent", "label", "stance", "conviction",
           "target", "weight", "thesis_hash"]


def _thesis_hash(v: dict) -> str:
    return hashlib.sha1((v.get("thesis") or "").encode()).hexdigest()[:10]


def log_agent_votes(
    swarm_results: list[dict],
    weights: dict[str, float],
    path: Path | str = AGENT_VOTES_PATH,
) -> None:
    """Append one row per (ticker, agent) vote."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists()
    today = date.today().isoformat()
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(COLUMNS)
        for r in swarm_results:
            for v in r.get("agents", []):
                w.writerow([
                    today, r["ticker"], v["agent"], v.get("label", ""),
                    v["stance"], v.get("conviction"), v.get("target"),
                    weights.get(v["agent"], ""), _thesis_hash(v),
                ])


def compute_agent_hitrate(
    agent: str,
    horizon: str = "ret_21d",
    votes_path: Path | str = AGENT_VOTES_PATH,
    tracker_path: Path | str = TRACKER_PATH,
) -> dict[str, Any]:
    """
    Join agent_votes with matured signal_tracker rows. Returns stats per
    (agent, stance) bucket.
    """
    votes_path = Path(votes_path)
    if not votes_path.exists():
        return {}

    votes = pd.read_csv(votes_path)
    votes = votes[votes["agent"] == agent]
    if votes.empty:
        return {}

    tracker = pd.read_csv(tracker_path)
    if horizon not in tracker.columns:
        return {"error": f"{horizon} not in tracker; run backfill first"}

    merged = votes.merge(tracker[["date", "ticker", horizon]], on=["date", "ticker"],
                         how="left")
    merged[horizon] = pd.to_numeric(merged[horizon], errors="coerce")
    matured = merged.dropna(subset=[horizon])

    out: dict[str, Any] = {"agent": agent, "horizon": horizon,
                           "total_votes": int(len(merged)),
                           "matured": int(len(matured))}
    for stance in ["Strong Buy", "Buy", "Hold", "Sell", "Strong Sell"]:
        bucket = matured[matured["stance"] == stance]
        if bucket.empty:
            continue
        rets = pd.to_numeric(bucket[horizon], errors="coerce").dropna()
        out[stance] = {
            "n": int(len(rets)),
            "mean_ret": float(rets.mean()),
            "hit_rate": float((rets > 0).mean()),
        }
    return out


def propose_weight_update(cfg: dict) -> dict[str, float]:
    """
    Read hit rates and propose new weights (do not write). A simple
    proportional-to-alpha rebalancer: weight_i ∝ max(0.02, mean_alpha_buy_i).
    Sums to 1.0. Prints the result; user edits signals.yaml by hand.
    """
    current = (cfg.get("swarm", {}) or {}).get("weights", {}) or {}
    scores: dict[str, float] = {}
    for agent in current.keys():
        stats = compute_agent_hitrate(agent)
        buy = stats.get("Strong Buy") or stats.get("Buy")
        alpha = (buy or {}).get("mean_ret", 0.0) or 0.0
        scores[agent] = max(0.02, alpha)
    total = sum(scores.values()) or 1.0
    return {a: round(s / total, 3) for a, s in scores.items()}


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--report", action="store_true", help="Print per-agent hit rates")
    p.add_argument("--propose-weights", action="store_true",
                   help="Print a proposed weight update (no writes)")
    p.add_argument("--horizon", default="ret_21d")
    args = p.parse_args()

    cfg = load_config()

    if args.propose_weights:
        proposed = propose_weight_update(cfg)
        print("\nProposed weights (sum=1.0):")
        for a, w in sorted(proposed.items(), key=lambda x: -x[1]):
            print(f"  {a:<14} {w:.3f}")
        return 0

    if args.report:
        for agent in ((cfg.get("swarm") or {}).get("weights") or {}).keys():
            stats = compute_agent_hitrate(agent, args.horizon)
            if not stats:
                print(f"\n{agent}: no votes yet.")
                continue
            print(f"\n{agent} — matured={stats.get('matured')}/"
                  f"{stats.get('total_votes')} on {args.horizon}:")
            for stance in ["Strong Buy", "Buy", "Hold", "Sell", "Strong Sell"]:
                if stance in stats:
                    b = stats[stance]
                    print(f"  {stance:<12} n={b['n']:>3} "
                          f"mean={b['mean_ret']*100:+.2f}% hit={b['hit_rate']*100:.0f}%")
        return 0

    p.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
