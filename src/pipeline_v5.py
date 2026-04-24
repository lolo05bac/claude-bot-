"""
src/pipeline_v5.py — Alpha Hunter Bot v5 entry point

The signal-accuracy overhaul. Keeps run_v4.py frozen; this is the new
path the user runs once they want v5 behavior. Stages reuse v4's
Finviz/yfinance/quick-score logic via thin adapters, then add:
  - real SEC Form 4 insider index (src.v5.insider)
  - forward catalyst calendar (src.v5.catalysts)
  - structured Haiku research (src.v5.research)
  - differentiated 11-agent swarm (src.v5.swarm)
  - per-agent vote tracking (src.v5.attribution)
  - forward-return tracker (src.v5.tracker)

Usage:
    python3 -m src.pipeline_v5                        # full market scan
    python3 -m src.pipeline_v5 --watchlist            # 32-ticker harness (~$2)
    python3 -m src.pipeline_v5 --watchlist --no-deepdive --offline
    python3 -m src.pipeline_v5 --stop-after research
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.v5.insider import build_insider_index, score_insider, load_config  # noqa: E402
from src.v5.catalysts import get_earnings_window, get_scheduled_catalysts, score_catalyst_calendar  # noqa: E402
from src.v5.research import research_ticker_structured, score_structured, ResearchCache  # noqa: E402
from src.v5.swarm import run_swarm_v5, STANCE_MAP  # noqa: E402
from src.v5.tracker import log_signal_v5, ensure_header, V5_COLUMNS  # noqa: E402
from src.v5.attribution import log_agent_votes  # noqa: E402
from src.v5.megaprompt import SYSTEM_PROMPT as MEGAPROMPT_SYSTEM, format_deepdive_prompt  # noqa: E402


CORE_WATCHLIST = [
    "KLAR", "OSCR", "WYFI", "DEFT", "FOUR", "UPST", "NOW", "CPNG",
    "SNAP", "PINS", "HIMS", "AFRM", "DUOL", "LCID", "SOFI",
    "AAOI", "FLY", "RKLB", "PL", "ASTS", "NVDA", "MSFT", "AMZN", "META",
    "CRWV", "VRT", "APP", "AXTI", "MU", "SMCI", "PLTR", "COIN",
]

STAGES = ["scan", "insider", "fetch", "catalysts", "research", "quickscore",
          "swarm", "deepdive"]


def _log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ── STAGE 1: SCAN ─────────────────────────────────────────────────────

def stage_scan(watchlist_only: bool) -> list[tuple[str, list[str]]]:
    """Use v4's Finviz scan if full-market; else just the watchlist."""
    if watchlist_only:
        _log("STAGE 1: watchlist-only mode, skipping Finviz (32 tickers)")
        return [(t, ["core_watchlist"]) for t in CORE_WATCHLIST]

    _log("STAGE 1: Finviz full-market scan (reusing v4's 20 screeners)")
    # Lazy import — avoid finvizfinance in watchlist runs
    import importlib.util
    v4_path = _PROJECT_ROOT / "run_v4.py"
    spec = importlib.util.spec_from_file_location("run_v4", v4_path)
    v4 = importlib.util.module_from_spec(spec)  # type: ignore
    assert spec and spec.loader
    spec.loader.exec_module(v4)  # type: ignore
    ranked = v4.scan_market()
    return ranked


# ── STAGE 2: FETCH (yfinance) ─────────────────────────────────────────

def stage_fetch(ranked: list[tuple[str, list[str]]], max_tickers: int = 200) -> dict[str, dict]:
    import yfinance as yf  # type: ignore
    tickers = [t for t, _ in ranked[:max_tickers]]
    _log(f"STAGE 2: fetching yfinance data for {len(tickers)} tickers")
    results: dict[str, dict] = {}
    for t in tickers:
        try:
            info = yf.Ticker(t).info or {}
            price = info.get("currentPrice", info.get("regularMarketPrice", 0))
            if not price:
                continue
            high52 = info.get("fiftyTwoWeekHigh", 0)
            low52 = info.get("fiftyTwoWeekLow", 0)
            screens = next((s for tk, s in ranked if tk == t), [])
            results[t] = {
                "ticker": t, "price": round(price, 2),
                "market_cap": info.get("marketCap", 0),
                "sector": info.get("sector", ""),
                "industry": info.get("industry", ""),
                "pe": info.get("trailingPE"), "fwd_pe": info.get("forwardPE"),
                "ps": info.get("priceToSalesTrailing12Months"),
                "peg": info.get("pegRatio"),
                "rev_ttm": info.get("totalRevenue", 0),
                "rev_growth": round((info.get("revenueGrowth", 0) or 0) * 100, 1),
                "gross_margin": round((info.get("grossMargins", 0) or 0) * 100, 1),
                "op_margin": round((info.get("operatingMargins", 0) or 0) * 100, 1),
                "net_margin": round((info.get("profitMargins", 0) or 0) * 100, 1),
                "roe": round((info.get("returnOnEquity", 0) or 0) * 100, 1),
                "de": info.get("debtToEquity"),
                "fcf": info.get("freeCashflow", 0),
                "short_pct": round((info.get("shortPercentOfFloat", 0) or 0) * 100, 1),
                "analyst_target": info.get("targetMeanPrice"),
                "analyst_rec": info.get("recommendationKey", ""),
                "pct_52h": round((price - high52) / high52 * 100, 1) if high52 else None,
                "pct_52l": round((price - low52) / low52 * 100, 1) if low52 else None,
                "beta": info.get("beta"),
                "screens": screens,
            }
        except Exception:
            continue
    _log(f"STAGE 2: {len(results)} tickers fetched")
    return results


# ── STAGE 3: CATALYSTS ────────────────────────────────────────────────

def stage_catalysts(data: dict[str, dict]) -> dict[str, dict]:
    _log(f"STAGE 3: forward catalyst calendar for {len(data)} tickers")
    out: dict[str, dict] = {}
    for t in data:
        window = get_earnings_window(t)
        out[t] = {"window": window, "scheduled": get_scheduled_catalysts(t)}
    return out


# ── STAGE 4: QUICK-SCORE ──────────────────────────────────────────────

def stage_quickscore(
    data: dict[str, dict],
    insider_index: dict[str, dict],
    catalysts: dict[str, dict],
    cfg: dict,
) -> list[dict]:
    _log(f"STAGE 4: quick-score {len(data)} tickers "
         "(fundamentals + real insider + forward catalyst)")
    scored: list[dict] = []
    for t, s in data.items():
        score = len(s.get("screens", []))
        tags: list[str] = list(s.get("screens", []))

        # Valuation priors (same as v4)
        peg, ps, pe = s.get("peg"), s.get("ps"), s.get("pe")
        if isinstance(peg, (int, float)) and 0 < peg < 1:
            score += 2; tags.append("peg<1")
        if isinstance(ps, (int, float)) and 0 < ps < 2:
            score += 1; tags.append("ps<2")
        if isinstance(pe, (int, float)) and 0 < pe < 12:
            score += 1; tags.append("pe<12")
        rg = float(s.get("rev_growth") or 0)
        if rg > 50:
            score += 3; tags.append("rev50%+")
        elif rg > 25:
            score += 2; tags.append("rev25%+")
        elif rg > 10:
            score += 1; tags.append("rev10%+")
        si = float(s.get("short_pct") or 0)
        if si > cfg["short"]["squeeze_pct"]:
            score += cfg["short"]["score"]; tags.append(f"short{si:.0f}%")
        elif si > cfg["short"]["moderate_pct"]:
            score += cfg["short"]["score_moderate"]; tags.append(f"short{si:.0f}%")
        roe = float(s.get("roe") or 0)
        if roe > 20:
            score += 1; tags.append(f"ROE{roe:.0f}")

        # REAL insider (v5)
        ins_score, ins_tags = score_insider(t, insider_index, cfg)
        score += ins_score
        tags.extend(ins_tags)

        # Catalyst calendar (v5)
        cat = catalysts.get(t, {}).get("window") or {}
        cat_score, cat_tags = score_catalyst_calendar(cat, cfg)
        score += cat_score
        tags.extend(cat_tags)

        scored.append({
            "ticker": t, "score": score, "tags": tags, "data": s,
            "insider": insider_index.get(t),
            "catalysts": catalysts.get(t, {}),
        })
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored


# ── STAGE 5: STRUCTURED RESEARCH ─────────────────────────────────────

def stage_research(client, scored: list[dict], cfg: dict,
                   max_research: int, offline: bool) -> list[dict]:
    top = scored[:max_research]
    _log(f"STAGE 5: structured research on top {len(top)} "
         f"(offline={'yes' if offline else 'no'})")
    cache = ResearchCache()
    for i, c in enumerate(top):
        t = c["ticker"]
        if offline:
            cached = cache.get(t, c["data"])
            c["research_struct"] = cached or {"summary": "offline, no cache"}
            continue
        data = research_ticker_structured(client, t, c["data"], cache=cache)
        c["research_struct"] = data
        # Re-score using structured fields only
        delta, rtags = score_structured(data, cfg)
        c["score"] += delta
        c["tags"].extend(rtags)
        if (i + 1) % 10 == 0:
            _log(f"  researched {i+1}/{len(top)}")
        time.sleep(0.2)
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored


# ── STAGE 6: SWARM ────────────────────────────────────────────────────

def stage_swarm(client, scored: list[dict], cfg: dict,
                dump_packets: bool) -> list[dict]:
    max_swarm = cfg.get("swarm", {}).get("max_swarm", 30)
    max_debate = cfg.get("swarm", {}).get("max_debate", 10)
    top = scored[:max_swarm]
    _log(f"STAGE 6: swarm on top {len(top)} (Sonnet, debate on top {max_debate})")
    dump_dir = _PROJECT_ROOT / "data" / "cache" / "agent_inputs" if dump_packets else None
    return run_swarm_v5(client, top, cfg, debate_top=max_debate,
                        dump_packets_dir=dump_dir)


# ── STAGE 7: DEEPDIVE (reuse v4's deep_dive) ──────────────────────────

def stage_deepdive(client, swarm_results: list[dict], cfg: dict) -> list[dict]:
    max_dd = cfg.get("deepdive", {}).get("max_tickers", 5)
    min_conv = cfg.get("deepdive", {}).get("min_conviction", 6.5)
    top = [r for r in swarm_results
           if r["consensus"] in ("Strong Buy", "Buy")
           and r["conviction"] >= min_conv][:max_dd]
    if not top:
        top = swarm_results[:3]
    _log(f"STAGE 7: deep-dive on {len(top)} (Sonnet + web_search)")
    SONNET = "claude-sonnet-4-6"
    for r in top:
        t = r["ticker"]
        d = r["data"]
        user_content = format_deepdive_prompt(
            ticker=t, price=d.get("price"), market_cap=d.get("market_cap", 0),
            sector=d.get("sector", ""), tags=r.get("tags") or [],
            insider=r.get("insider"), catalysts=r.get("catalysts"),
            research_struct=r.get("research_struct"),
            consensus=r["consensus"], conviction=r["conviction"],
            target=r.get("target"),
        )
        _log(f"  MegaPrompt deep-dive on {t}...")
        try:
            resp = client.messages.create(
                model=SONNET, max_tokens=6000,
                system=MEGAPROMPT_SYSTEM,
                tools=[{"type": "web_search_20250305", "name": "web_search"}],
                messages=[{"role": "user", "content": user_content}],
            )
            r["deep_dive"] = " ".join(b.text for b in resp.content if hasattr(b, "text"))
        except Exception as e:
            r["deep_dive"] = f"Deep-dive error: {str(e)[:120]}"
    return top


# ── STAGE 8: REPORT + TRACK ──────────────────────────────────────────

def stage_report(swarm_results: list[dict], deep_dives: list[dict], cfg: dict) -> Path:
    _log("STAGE 8: writing report + logging signals")
    now = datetime.now()
    reports = _PROJECT_ROOT / "data" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    path = reports / f"{now.strftime('%Y%m%d_%H%M')}_v5.md"

    lines: list[str] = []
    lines.append(f"# Alpha Hunter v5 — {now.strftime('%Y-%m-%d %H:%M')}\n")
    lines.append(f"Analyzed {len(swarm_results)} swarm tickers, deep-dived {len(deep_dives)}\n")
    lines.append("## Top signals\n")
    lines.append("| Ticker | Price | Consensus | Conv | Upside | Tags |")
    lines.append("|---|---|---|---|---|---|")
    for r in swarm_results[:25]:
        lines.append(f"| {r['ticker']} | ${r['price']} | {r['consensus']} | "
                     f"{r['conviction']} | {r['upside']} | "
                     f"{', '.join((r.get('tags') or [])[:4])} |")
    lines.append("\n## Deep-dives\n")
    for r in deep_dives:
        lines.append(f"### {r['ticker']} — {r['consensus']} (conviction {r['conviction']})")
        lines.append(r.get("deep_dive", ""))
        lines.append("")
    path.write_text("\n".join(lines))

    ensure_header()
    for r in swarm_results:
        log_signal_v5({
            "date": now.strftime("%Y-%m-%d"),
            "ticker": r["ticker"],
            "price": r["price"],
            "consensus": r["consensus"],
            "conviction": r["conviction"],
            "disagreement": r["disagreement"],
            "target": r.get("target") or "",
            "upside": r.get("upside") or "",
            "key_tags": "|".join((r.get("tags") or [])[:8]),
            "market_cap": r.get("market_cap") or "",
        })
    log_agent_votes(swarm_results, (cfg.get("swarm") or {}).get("weights") or {})
    _log(f"report: {path}")
    return path


# ── MAIN ──────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Alpha Hunter Bot v5")
    p.add_argument("--watchlist", action="store_true",
                   help="Skip Finviz, use CORE_WATCHLIST (32 tickers)")
    p.add_argument("--stop-after", choices=STAGES, default=None)
    p.add_argument("--no-deepdive", action="store_true")
    p.add_argument("--offline", action="store_true",
                   help="Use cached research, no Haiku calls")
    p.add_argument("--dump-packets", action="store_true",
                   help="Write per-agent input packets to data/cache/agent_inputs/")
    p.add_argument("--max-fetch", type=int, default=200)
    p.add_argument("--max-research", type=int, default=200)
    args = p.parse_args(argv)

    cfg = load_config()

    if not os.getenv("ANTHROPIC_API_KEY"):
        print("ERROR: set ANTHROPIC_API_KEY")
        return 1

    import anthropic  # type: ignore
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

    ranked = stage_scan(args.watchlist)
    if args.stop_after == "scan":
        print(f"STOPPED after scan — {len(ranked)} tickers")
        return 0

    _log(f"STAGE 1.5: EDGAR Form 4 insider index "
         f"(last {cfg['insider']['lookback_days']}d)")
    insider_index = build_insider_index(
        days=cfg["insider"]["lookback_days"],
        min_value=cfg["insider"]["min_value_usd"],
    )
    _log(f"  -> {len(insider_index)} tickers with insider buying")
    if args.stop_after == "insider":
        return 0

    data = stage_fetch(ranked, max_tickers=args.max_fetch)
    if args.stop_after == "fetch":
        return 0

    catalysts = stage_catalysts(data)
    if args.stop_after == "catalysts":
        return 0

    scored = stage_quickscore(data, insider_index, catalysts, cfg)
    if args.stop_after == "quickscore":
        for c in scored[:15]:
            print(f"  {c['ticker']:6s} score={c['score']:>3} "
                  f"{', '.join(c['tags'][:6])}")
        return 0

    scored = stage_research(client, scored, cfg, args.max_research, args.offline)
    if args.stop_after == "research":
        for c in scored[:15]:
            rs = c.get("research_struct") or {}
            print(f"  {c['ticker']:6s} score={c['score']:>3} "
                  f"act13D={bool((rs.get('activist_13d') or {}).get('present'))} "
                  f"contracts={len(rs.get('contracts') or [])} "
                  f"upcoming={len(rs.get('upcoming_catalysts') or [])}")
        return 0

    swarm_results = stage_swarm(client, scored, cfg, args.dump_packets)
    if args.stop_after == "swarm":
        return 0

    deep_dives = []
    if not args.no_deepdive:
        deep_dives = stage_deepdive(client, swarm_results, cfg)

    stage_report(swarm_results, deep_dives, cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
