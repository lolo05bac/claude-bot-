"""
run.py — Full daily pipeline
Takes the prefilter output, runs strategy scoring, swarm council (real Claude API),
and generates a markdown report with trade signals.

Usage:
    python3 run.py

Requires ANTHROPIC_API_KEY in environment.
"""

import asyncio
import json
import os
import sys
from datetime import datetime, date
from pathlib import Path

# ── check for API key early ──────────────────────────────────────────
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY")
if not ANTHROPIC_KEY:
    print("ERROR: Set ANTHROPIC_API_KEY first.  Run:  source ~/.alpha_bot_keys")
    sys.exit(1)

try:
    import anthropic
except ImportError:
    print("Installing anthropic SDK...")
    os.system("pip install anthropic")
    import anthropic

try:
    import yfinance as yf
    import pandas as pd
except ImportError:
    print("Installing yfinance + pandas...")
    os.system("pip install yfinance pandas")
    import yfinance as yf
    import pandas as pd

# ═══════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════

UNIVERSE = [
    # Mega-cap anchors
    "MSFT", "AMZN", "META", "GOOGL", "NVDA", "AAPL", "TSLA", "AVGO",
    # Our Alpha Hunter picks
    "KLAR", "OSCR", "WYFI", "DEFT", "FOUR", "UPST", "NOW", "CPNG",
    # Swing / squeeze candidates
    "SNAP", "PINS", "HIMS", "AFRM", "DUOL", "LCID", "SOFI",
    # AI infrastructure / rockets
    "AAOI", "COHR", "LITE", "AXTI", "SKYT", "CRWV", "VRT", "APP",
    # Space
    "FLY", "RKLB", "PL", "ASTS",
    # Semis / memory
    "MU", "QCOM", "MRVL", "SMCI",
    # Fintech / payments
    "PYPL", "SQ", "MELI",
    # Other watchlist
    "ENPH", "SOUN", "QUBT", "MGNI", "CFLT", "PDD", "NVO",
    "ORCL", "ZG", "TTD", "COIN", "HOOD", "WOLF", "PLTR",
    "RDFN", "IONQ",
]

# How many top candidates to send to the swarm (costs ~$0.01 each with Haiku)
MAX_SWARM_CANDIDATES = 8

# ═══════════════════════════════════════════════════════════════════════
# STEP 1: FETCH REAL MARKET DATA
# ═══════════════════════════════════════════════════════════════════════

def fetch_data(tickers):
    """Pull price + fundamentals from Yahoo Finance."""
    print(f"\n[1/4] Fetching data for {len(tickers)} tickers...")
    results = {}
    failed = []

    for t in tickers:
        try:
            tk = yf.Ticker(t)
            info = tk.info or {}
            hist = tk.history(period="6mo")

            if hist.empty or "currentPrice" not in info:
                failed.append(t)
                continue

            price = info.get("currentPrice", info.get("regularMarketPrice", 0))
            if not price or price == 0:
                failed.append(t)
                continue

            # RSI calculation (14-day)
            rsi = None
            if len(hist) >= 15:
                delta = hist["Close"].diff()
                gain = delta.where(delta > 0, 0).rolling(14).mean()
                loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
                rs = gain / loss.replace(0, 1e-9)
                rsi_series = 100 - (100 / (1 + rs))
                rsi = round(float(rsi_series.iloc[-1]), 1) if not rsi_series.empty else None

            # 52-week high/low
            high_52 = info.get("fiftyTwoWeekHigh", 0)
            low_52 = info.get("fiftyTwoWeekLow", 0)
            pct_from_high = (price - high_52) / high_52 if high_52 else None
            pct_from_low = (price - low_52) / low_52 if low_52 else None

            results[t] = {
                "ticker": t,
                "price": round(price, 2),
                "market_cap": info.get("marketCap", 0),
                "sector": info.get("sector", ""),
                "industry": info.get("industry", ""),
                "pe_ratio": info.get("trailingPE"),
                "forward_pe": info.get("forwardPE"),
                "ps_ratio": info.get("priceToSalesTrailing12Months"),
                "peg_ratio": info.get("pegRatio"),
                "revenue_ttm": info.get("totalRevenue", 0),
                "revenue_growth": round((info.get("revenueGrowth", 0) or 0) * 100, 1),
                "gross_margin": round((info.get("grossMargins", 0) or 0) * 100, 1),
                "operating_margin": round((info.get("operatingMargins", 0) or 0) * 100, 1),
                "profit_margin": round((info.get("profitMargins", 0) or 0) * 100, 1),
                "roe": round((info.get("returnOnEquity", 0) or 0) * 100, 1),
                "debt_to_equity": info.get("debtToEquity"),
                "fcf": info.get("freeCashflow", 0),
                "rsi_14": rsi,
                "short_pct": round((info.get("shortPercentOfFloat", 0) or 0) * 100, 1),
                "analyst_target": info.get("targetMeanPrice"),
                "analyst_recommendation": info.get("recommendationKey", ""),
                "pct_from_52w_high": round(pct_from_high * 100, 1) if pct_from_high else None,
                "pct_from_52w_low": round(pct_from_low * 100, 1) if pct_from_low else None,
                "earnings_date": None,  # filled below
                "beta": info.get("beta"),
            }

            # Earnings date
            cal = tk.calendar
            if cal is not None:
                if isinstance(cal, pd.DataFrame) and "Earnings Date" in cal.index:
                    ed = cal.loc["Earnings Date"].iloc[0]
                    if hasattr(ed, "date"):
                        results[t]["earnings_date"] = str(ed.date())
                elif isinstance(cal, dict) and "Earnings Date" in cal:
                    dates = cal["Earnings Date"]
                    if dates:
                        results[t]["earnings_date"] = str(dates[0].date()) if hasattr(dates[0], "date") else str(dates[0])

            print(f"  OK  {t:6s} ${price:>8.2f}  rev_growth={results[t]['revenue_growth']:>6.1f}%  short={results[t]['short_pct']:>5.1f}%")

        except Exception as e:
            failed.append(t)
            print(f"  ERR {t:6s}: {e}")

    if failed:
        print(f"\n  Failed: {failed}")
    print(f"  Loaded {len(results)} / {len(tickers)} tickers\n")
    return results


# ═══════════════════════════════════════════════════════════════════════
# STEP 2: QUICK-SCORE (mechanical — no LLM)
# ═══════════════════════════════════════════════════════════════════════

def quick_score(data):
    """Rank candidates by a composite of triggered screens."""
    print("[2/4] Quick-scoring all candidates...")
    scored = []

    for t, s in data.items():
        score = 0
        screens = []

        # Valuation
        peg = s.get("peg_ratio")
        if peg and 0 < peg < 1.0:
            score += 2; screens.append("peg<1")
        ps = s.get("ps_ratio")
        if ps and 0 < ps < 2.0:
            score += 1; screens.append("ps<2")
        pe = s.get("pe_ratio")
        if pe and 0 < pe < 12:
            score += 1; screens.append("pe<12")

        # Growth
        rg = s.get("revenue_growth", 0)
        if rg > 50:
            score += 3; screens.append("rev_50%+")
        elif rg > 25:
            score += 2; screens.append("rev_25%+")
        elif rg > 10:
            score += 1; screens.append("rev_10%+")

        # Short squeeze
        si = s.get("short_pct", 0)
        if si > 20:
            score += 2; screens.append(f"short_{si:.0f}%")
        elif si > 15:
            score += 1; screens.append(f"short_{si:.0f}%")

        # RSI extremes
        rsi = s.get("rsi_14")
        if rsi and rsi < 30:
            score += 2; screens.append(f"RSI_{rsi:.0f}_oversold")
        elif rsi and rsi > 80:
            score += 1; screens.append(f"RSI_{rsi:.0f}_overbought")

        # Near 52-week low
        pct_low = s.get("pct_from_52w_low")
        if pct_low is not None and pct_low < 10:
            score += 1; screens.append("near_52w_low")

        # Near 52-week high (breakout)
        pct_high = s.get("pct_from_52w_high")
        if pct_high is not None and pct_high > -5:
            score += 1; screens.append("near_52w_high")

        # Quality
        roe = s.get("roe", 0)
        if roe > 20:
            score += 1; screens.append(f"ROE_{roe:.0f}%")

        # FCF yield
        fcf = s.get("fcf", 0)
        mc = s.get("market_cap", 1)
        if fcf and mc and mc > 0:
            fcf_yield = fcf / mc
            if fcf_yield > 0.08:
                score += 1; screens.append(f"FCF_yield_{fcf_yield*100:.0f}%")

        # Earnings catalyst
        ed = s.get("earnings_date")
        if ed:
            try:
                days = (datetime.strptime(ed, "%Y-%m-%d").date() - date.today()).days
                if 0 <= days <= 14:
                    score += 1; screens.append(f"earnings_{days}d")
            except:
                pass

        scored.append({
            "ticker": t,
            "score": score,
            "screens": screens,
            "data": s,
        })

    scored.sort(key=lambda x: x["score"], reverse=True)

    print(f"\n  {'TICKER':<8} {'PRICE':>8} {'SCORE':>5}  SCREENS")
    print("  " + "-" * 70)
    for c in scored[:20]:
        d = c["data"]
        print(f"  {c['ticker']:<8} ${d['price']:>7.2f} {c['score']:>5}  {', '.join(c['screens'])}")

    return scored


# ═══════════════════════════════════════════════════════════════════════
# STEP 3: SWARM COUNCIL — 6 AI agents analyze top candidates
# ═══════════════════════════════════════════════════════════════════════

AGENTS = {
    "Value Investor": {
        "weight": 0.20,
        "prompt": "You are a disciplined value investor (Benjamin Graham / Seth Klarman). Focus on: margin of safety, P/E, P/S, FCF yield, asset backing. Be skeptical of stories.",
    },
    "Growth Hunter": {
        "weight": 0.15,
        "prompt": "You are a growth investor (Peter Lynch / Ron Baron). Focus on: revenue growth rate, TAM expansion, operating leverage, network effects. Comfortable paying up for quality growth.",
    },
    "Smart Money": {
        "weight": 0.25,
        "prompt": "You are a smart-money tracker. Focus on: insider buying/selling patterns, short interest, institutional positioning, unusual options flow. The best signal is what informed players do with their own money.",
    },
    "Contrarian": {
        "weight": 0.15,
        "prompt": "You are a contrarian (Michael Burry / David Einhorn). Your DEFAULT is skeptical. Look for: accounting red flags, unsustainable margins, competitive erosion, bubble signs. If you can't find a reason to be short, say so.",
    },
    "Macro Strategist": {
        "weight": 0.10,
        "prompt": "You are a macro strategist (Stan Druckenmiller). Focus on: sector regime, rate cycle, geopolitical risk, currency exposure. Evaluate whether macro tailwinds or headwinds dominate.",
    },
    "Quant Analyst": {
        "weight": 0.15,
        "prompt": "You are a quant analyst. Focus on: value factor, momentum factor, quality factor, mean reversion signals, technical levels. No stories — just numbers.",
    },
}

STANCE_MAP = {"Strong Buy": 2, "Buy": 1, "Hold": 0, "Sell": -1, "Strong Sell": -2}


async def run_swarm(candidates, data):
    """Run the 6-agent swarm on top candidates using real Claude API."""
    top = candidates[:MAX_SWARM_CANDIDATES]
    print(f"\n[3/4] Swarm council analyzing {len(top)} candidates...")
    print(f"      Using {len(AGENTS)} agents × {len(top)} stocks = {len(AGENTS)*len(top)} API calls")
    print(f"      Model: claude-haiku-4-5-20251001 (fast + cheap)\n")

    client = anthropic.Anthropic(api_key=ANTHROPIC_KEY)
    results = []

    for candidate in top:
        ticker = candidate["ticker"]
        d = candidate["data"]
        print(f"  Analyzing {ticker}...", end="", flush=True)

        # Build fact sheet
        fact_sheet = f"""Ticker: {ticker}
Price: ${d['price']} | Market cap: ${d.get('market_cap',0)/1e9:.2f}B
Sector: {d.get('sector','')} | Industry: {d.get('industry','')}

Valuation: P/E={d.get('pe_ratio','n/a')} | Fwd P/E={d.get('forward_pe','n/a')} | P/S={d.get('ps_ratio','n/a')} | PEG={d.get('peg_ratio','n/a')}
Growth: Revenue growth={d.get('revenue_growth',0)}% YoY | Revenue TTM=${(d.get('revenue_ttm',0) or 0)/1e9:.2f}B
Margins: Gross={d.get('gross_margin',0)}% | Operating={d.get('operating_margin',0)}% | Net={d.get('profit_margin',0)}%
Quality: ROE={d.get('roe',0)}% | D/E={d.get('debt_to_equity','n/a')} | Beta={d.get('beta','n/a')}
Technicals: RSI(14)={d.get('rsi_14','n/a')} | vs 52w high={d.get('pct_from_52w_high','n/a')}% | vs 52w low={d.get('pct_from_52w_low','n/a')}%
Positioning: Short interest={d.get('short_pct',0)}% | Analyst target=${d.get('analyst_target','n/a')} | Consensus={d.get('analyst_recommendation','')}
Events: Earnings={d.get('earnings_date','n/a')}
Quick-score screens triggered: {', '.join(candidate['screens'])}"""

        # Run each agent
        agent_results = []
        for agent_name, agent_cfg in AGENTS.items():
            try:
                response = client.messages.create(
                    model="claude-haiku-4-5-20251001",
                    max_tokens=300,
                    system=agent_cfg["prompt"] + """

RESPOND IN STRICT JSON ONLY. No markdown, no backticks, no preamble:
{"stance": "Strong Buy|Buy|Hold|Sell|Strong Sell", "conviction": <1-10>, "target": <12mo price target as number or null>, "thesis": "<2 sentences max>", "risk": "<1 sentence>"}""",
                    messages=[{"role": "user", "content": f"Analyze this stock for a 6-month swing or position trade:\n\n{fact_sheet}"}],
                )
                raw = response.content[0].text.strip()
                # Clean up potential markdown wrapping
                if raw.startswith("```"):
                    raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0]
                parsed = json.loads(raw)
                agent_results.append({
                    "agent": agent_name,
                    "weight": agent_cfg["weight"],
                    **parsed,
                })
            except json.JSONDecodeError:
                agent_results.append({
                    "agent": agent_name, "weight": agent_cfg["weight"],
                    "stance": "Hold", "conviction": 5, "target": None,
                    "thesis": f"[parse error: {raw[:80]}]", "risk": "Parse error",
                })
            except Exception as e:
                agent_results.append({
                    "agent": agent_name, "weight": agent_cfg["weight"],
                    "stance": "Hold", "conviction": 5, "target": None,
                    "thesis": f"[API error]", "risk": str(e)[:60],
                })

        # Synthesize consensus
        total_weight = sum(a["weight"] for a in agent_results)
        weighted_stance = sum(
            STANCE_MAP.get(a["stance"], 0) * a["weight"]
            for a in agent_results
        ) / total_weight

        avg_conviction = sum(
            a.get("conviction", 5) * a["weight"]
            for a in agent_results
        ) / total_weight

        targets = [a["target"] for a in agent_results if a.get("target") and isinstance(a["target"], (int, float))]
        avg_target = sum(targets) / len(targets) if targets else None

        # Disagreement index
        stances = [STANCE_MAP.get(a["stance"], 0) for a in agent_results]
        mean_s = sum(stances) / len(stances)
        variance = sum((s - mean_s) ** 2 for s in stances) / len(stances)
        disagreement = min((variance ** 0.5) / 2.0, 1.0)

        if weighted_stance >= 1.3: consensus = "Strong Buy"
        elif weighted_stance >= 0.5: consensus = "Buy"
        elif weighted_stance >= -0.5: consensus = "Hold"
        elif weighted_stance >= -1.3: consensus = "Sell"
        else: consensus = "Strong Sell"

        upside = f"{((avg_target/d['price'])-1)*100:+.0f}%" if avg_target and d["price"] else "n/a"

        results.append({
            "ticker": ticker,
            "price": d["price"],
            "consensus": consensus,
            "weighted_stance": round(weighted_stance, 2),
            "conviction": round(avg_conviction, 1),
            "disagreement": round(disagreement, 2),
            "target": round(avg_target, 2) if avg_target else None,
            "upside": upside,
            "agents": agent_results,
            "screens": candidate["screens"],
            "data": d,
        })

        emoji = {"Strong Buy": "🟢", "Buy": "🟡", "Hold": "⚪", "Sell": "🟠", "Strong Sell": "🔴"}
        print(f" {emoji.get(consensus,'?')} {consensus:12s} conviction={avg_conviction:.1f}  target=${avg_target or 0:.0f} ({upside})")

    results.sort(key=lambda x: x["weighted_stance"], reverse=True)
    return results


# ═══════════════════════════════════════════════════════════════════════
# STEP 4: GENERATE REPORT
# ═══════════════════════════════════════════════════════════════════════

def generate_report(swarm_results):
    """Build a markdown report with the swarm verdicts."""
    now = datetime.now()
    lines = []
    lines.append(f"# Alpha Hunter Bot — Daily Signal Report")
    lines.append(f"**{now:%A, %B %d, %Y at %H:%M}**\n")
    lines.append(f"Universe: {len(UNIVERSE)} tickers | Swarm analyzed: {len(swarm_results)} candidates")
    lines.append(f"Model: claude-haiku-4-5-20251001 | Agents: {len(AGENTS)}\n")

    lines.append("---\n")

    # Summary table
    lines.append("## Signal summary\n")
    lines.append("| Rank | Ticker | Price | Consensus | Conviction | Disagreement | Target | Upside | Screens |")
    lines.append("|------|--------|-------|-----------|------------|-------------|--------|--------|---------|")
    for i, r in enumerate(swarm_results, 1):
        tgt = f"${r['target']:.0f}" if r["target"] else "—"
        lines.append(f"| {i} | **{r['ticker']}** | ${r['price']:.2f} | **{r['consensus']}** | "
                     f"{r['conviction']:.1f}/10 | {r['disagreement']:.0%} | {tgt} | {r['upside']} | "
                     f"{', '.join(r['screens'][:3])} |")

    lines.append("")

    # Detailed agent verdicts for top 5
    lines.append("---\n")
    lines.append("## Detailed agent verdicts (top 5)\n")

    for r in swarm_results[:5]:
        lines.append(f"### {r['ticker']} — {r['consensus']} (conviction {r['conviction']:.1f}/10)\n")
        for a in r["agents"]:
            stance = a.get("stance", "Hold")
            conv = a.get("conviction", 5)
            tgt = f"${a['target']:.0f}" if a.get("target") and isinstance(a["target"], (int, float)) else "—"
            lines.append(f"**{a['agent']}** ({a['weight']:.0%} weight): {stance} · {conv}/10 · Target {tgt}")
            lines.append(f"> {a.get('thesis', 'n/a')}")
            lines.append(f"> Risk: {a.get('risk', 'n/a')}\n")
        lines.append("---\n")

    # Action items
    lines.append("## Action items\n")
    buys = [r for r in swarm_results if r["consensus"] in ("Strong Buy", "Buy")]
    holds = [r for r in swarm_results if r["consensus"] == "Hold"]
    avoids = [r for r in swarm_results if r["consensus"] in ("Sell", "Strong Sell")]

    if buys:
        lines.append("**BUY signals:**")
        for r in buys:
            lines.append(f"- {r['ticker']} at ${r['price']:.2f} → target ${r['target'] or '?'} ({r['upside']})")
    if holds:
        lines.append("\n**HOLD / watch:**")
        for r in holds:
            lines.append(f"- {r['ticker']} at ${r['price']:.2f} — needs more conviction")
    if avoids:
        lines.append("\n**AVOID:**")
        for r in avoids:
            lines.append(f"- {r['ticker']} — swarm says stay away")

    lines.append(f"\n\n---\n*Generated by Alpha Hunter Bot · {now:%Y-%m-%d %H:%M}*")

    report = "\n".join(lines)

    # Save to disk
    reports_dir = Path("data/reports")
    reports_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{now:%Y%m%d_%H%M}_signals.md"
    (reports_dir / filename).write_text(report)
    print(f"\n[4/4] Report saved to data/reports/{filename}")

    # Also print summary to terminal
    print("\n" + "=" * 70)
    print("  ALPHA HUNTER BOT — TODAY'S SIGNALS")
    print("=" * 70)
    for i, r in enumerate(swarm_results, 1):
        emoji = {"Strong Buy": "🟢", "Buy": "🟡", "Hold": "⚪", "Sell": "🟠", "Strong Sell": "🔴"}
        tgt = f"→ ${r['target']:.0f} ({r['upside']})" if r["target"] else ""
        print(f"  {i:2d}. {emoji.get(r['consensus'],'?')} {r['ticker']:6s} ${r['price']:>8.2f}  "
              f"{r['consensus']:12s} conviction={r['conviction']:.1f}  {tgt}")
    print("=" * 70)

    return report


# ═══════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════

async def main():
    print("=" * 70)
    print("  ALPHA HUNTER BOT — DAILY RUN")
    print(f"  {datetime.now():%A, %B %d, %Y at %H:%M}")
    print("=" * 70)

    # Step 1: Fetch
    data = fetch_data(UNIVERSE)
    if not data:
        print("ERROR: No data fetched. Check your internet connection.")
        return

    # Step 2: Quick-score
    scored = quick_score(data)

    # Step 3: Swarm
    swarm_results = await run_swarm(scored, data)

    # Step 4: Report
    report = generate_report(swarm_results)

    print(f"\nDone. Full report at data/reports/")
    print(f"Cost estimate: ~${len(AGENTS) * MAX_SWARM_CANDIDATES * 0.001:.3f} (Haiku is cheap)")


if __name__ == "__main__":
    asyncio.run(main())
