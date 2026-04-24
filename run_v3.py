"""
run_v3.py — Alpha Hunter Bot v3 (FULL MARKET SCANNER)

UPGRADES from v2:
  - Scans 1000+ stocks via Finviz screeners (not just 60 hand-picked)
  - 8 thematic screens that each search the ENTIRE US market
  - Finds stocks we've NEVER heard of — like AAOI before it ran 1,140%
  - Web search research + 6-agent swarm on the top candidates
  - Still keeps our core watchlist so we don't miss known setups

Pipeline:
  1. Run 8 market-wide screeners via Finviz (covers ~8000 US stocks)
  2. Merge & deduplicate → ~100-300 unique candidates
  3. Pull detailed data on top ~80 via Yahoo Finance
  4. Quick-score mechanically → rank all candidates
  5. Web research on top 10 (Claude + web search)
  6. Swarm council (6 agents) on top 10
  7. Generate report with BUY / HOLD / AVOID signals

Usage:
    python3 run_v3.py

Cost: ~$0.20-0.40 per run
Time: ~10-15 minutes
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime, date
from pathlib import Path

ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY")
if not ANTHROPIC_KEY:
    print("ERROR: Set ANTHROPIC_API_KEY first.  Run:  source ~/.alpha_bot_keys")
    sys.exit(1)

try:
    import anthropic
except ImportError:
    os.system("pip install anthropic")
    import anthropic

try:
    import yfinance as yf
    import pandas as pd
except ImportError:
    os.system("pip install yfinance pandas")
    import yfinance as yf
    import pandas as pd

try:
    from finvizfinance.screener.overview import Overview
except ImportError:
    print("Installing finvizfinance (market screener)...")
    os.system("pip install finvizfinance")
    from finvizfinance.screener.overview import Overview


# ═══════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════

# Our core watchlist — always included even if screeners miss them
CORE_WATCHLIST = [
    "KLAR", "OSCR", "WYFI", "DEFT", "FOUR", "UPST", "NOW", "CPNG",
    "SNAP", "PINS", "HIMS", "AFRM", "DUOL", "LCID",
    "AAOI", "FLY", "RKLB", "PL",
    "NVDA", "MSFT", "AMZN", "META",
]

MAX_DETAILED_TICKERS = 80     # pull Yahoo data for top N
MAX_SWARM_CANDIDATES = 10     # send top N to the swarm council
MIN_PRICE = 1.00
MIN_MARKET_CAP_M = 200        # $200M minimum market cap (in millions)


# ═══════════════════════════════════════════════════════════════════════
# STEP 1: SCAN THE FULL MARKET via Finviz screeners
# ═══════════════════════════════════════════════════════════════════════

def scan_full_market():
    """
    Run 8 thematic screeners against the ENTIRE US stock market (~8000 stocks).
    Each screener targets a different Alpha Hunter setup type.
    Returns a deduplicated list of tickers that passed at least one screen.
    """
    print(f"\n[1/7] Scanning full US market via 8 thematic screeners...")
    print(f"      (This searches ~8000 stocks per screen)\n")

    all_tickers = {}  # ticker -> list of screens it passed

    screeners = {
        # ── Alpha Hunter setups ──
        "insider_buying_value": {
            "desc": "Insider buying + undervalued (P/E < 15, insider transactions)",
            "filters": {
                "Price": "Over $1",
                "Market Cap.": "Mid ($2bln to $10bln)",
                "P/E": "Under 15",
                "Insider Transactions": "Positive (>0%)",
                "Average Volume": "Over 500K",
            }
        },
        "insider_buying_smallcap": {
            "desc": "Small-cap insider buying",
            "filters": {
                "Price": "Over $1",
                "Market Cap.": "Small ($300mln to $2bln)",
                "Insider Transactions": "Positive (>0%)",
                "Average Volume": "Over 200K",
            }
        },

        # ── Growth inflection (catches AAOI, FLY type) ──
        "revenue_rocket": {
            "desc": "Revenue growth > 25% + small/mid cap",
            "filters": {
                "Price": "Over $2",
                "Market Cap.": "Small ($300mln to $2bln)",
                "Sales growthqtr over qtr": "Over 25%",
                "Average Volume": "Over 200K",
            }
        },
        "revenue_rocket_mid": {
            "desc": "Revenue growth > 25% mid-cap",
            "filters": {
                "Price": "Over $5",
                "Market Cap.": "Mid ($2bln to $10bln)",
                "Sales growthqtr over qtr": "Over 25%",
                "Average Volume": "Over 300K",
            }
        },

        # ── Short squeeze setups ──
        "short_squeeze": {
            "desc": "High short interest > 15% + decent volume",
            "filters": {
                "Price": "Over $2",
                "Short Float": "Over 15%",
                "Average Volume": "Over 500K",
                "Market Cap.": "Over $300M",
            }
        },

        # ── Oversold quality bounce ──
        "oversold_quality": {
            "desc": "RSI oversold + positive margins (mean reversion on quality)",
            "filters": {
                "Price": "Over $5",
                "RSI (14)": "Oversold (30)",
                "Operating Margin": "Positive (>0%)",
                "Market Cap.": "Over $300M",
                "Average Volume": "Over 300K",
            }
        },

        # ── Near 52-week low with analyst upside ──
        "beaten_down_upside": {
            "desc": "Near 52-week low + analyst upside > 30%",
            "filters": {
                "Price": "Over $3",
                "52-Week Low": "0-10% above Low",
                "Analyst Recom.": "Buy or better",
                "Market Cap.": "Over $300M",
                "Average Volume": "Over 200K",
            }
        },

        # ── Breakout momentum ──
        "breakout_momentum": {
            "desc": "Near 52-week high + strong growth (riding the wave)",
            "filters": {
                "Price": "Over $5",
                "52-Week High": "0-5% below High",
                "EPS growthqtr over qtr": "Over 25%",
                "Market Cap.": "Over $300M",
                "Average Volume": "Over 300K",
            }
        },
    }

    for screen_name, screen_cfg in screeners.items():
        try:
            fscreen = Overview()
            fscreen.set_filter(filters_dict=screen_cfg["filters"])
            df = fscreen.screener_view()

            if df is not None and not df.empty:
                tickers = df["Ticker"].tolist()
                for t in tickers:
                    if t not in all_tickers:
                        all_tickers[t] = []
                    all_tickers[t].append(screen_name)
                print(f"  {screen_name:30s} → {len(tickers):>4d} stocks  | {screen_cfg['desc']}")
            else:
                print(f"  {screen_name:30s} →    0 stocks  | {screen_cfg['desc']}")

            time.sleep(1)  # rate-limit Finviz requests

        except Exception as e:
            print(f"  {screen_name:30s} → ERROR: {str(e)[:60]}")
            time.sleep(2)

    # Add core watchlist (always included)
    for t in CORE_WATCHLIST:
        if t not in all_tickers:
            all_tickers[t] = ["core_watchlist"]

    # Sort by number of screens passed (more screens = higher priority)
    ranked = sorted(all_tickers.items(), key=lambda x: len(x[1]), reverse=True)

    print(f"\n  TOTAL unique tickers found: {len(ranked)}")
    print(f"  Multi-screen hits (passed 2+ screens):")
    for t, screens in ranked[:15]:
        if len(screens) >= 2:
            print(f"    {t:6s} → {len(screens)} screens: {', '.join(screens)}")

    return ranked


# ═══════════════════════════════════════════════════════════════════════
# STEP 2: FETCH DETAILED DATA for top candidates
# ═══════════════════════════════════════════════════════════════════════

def fetch_detailed_data(ranked_tickers):
    """Pull Yahoo Finance data for the top N tickers."""
    top_tickers = [t for t, _ in ranked_tickers[:MAX_DETAILED_TICKERS]]
    print(f"\n[2/7] Fetching detailed data for top {len(top_tickers)} candidates...")

    results = {}
    failed = []

    for t in top_tickers:
        try:
            tk = yf.Ticker(t)
            info = tk.info or {}
            hist = tk.history(period="6mo")

            if hist.empty:
                failed.append(t)
                continue

            price = info.get("currentPrice", info.get("regularMarketPrice", 0))
            if not price or price == 0:
                failed.append(t)
                continue

            rsi = None
            if len(hist) >= 15:
                delta = hist["Close"].diff()
                gain = delta.where(delta > 0, 0).rolling(14).mean()
                loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
                rs = gain / loss.replace(0, 1e-9)
                rsi_s = 100 - (100 / (1 + rs))
                rsi = round(float(rsi_s.iloc[-1]), 1) if not rsi_s.empty else None

            high_52 = info.get("fiftyTwoWeekHigh", 0)
            low_52 = info.get("fiftyTwoWeekLow", 0)

            # Find which screens this ticker passed
            screens_passed = []
            for ticker, screens in ranked_tickers:
                if ticker == t:
                    screens_passed = screens
                    break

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
                "pct_from_52w_high": round((price - high_52) / high_52 * 100, 1) if high_52 else None,
                "pct_from_52w_low": round((price - low_52) / low_52 * 100, 1) if low_52 else None,
                "earnings_date": None,
                "beta": info.get("beta"),
                "finviz_screens": screens_passed,
            }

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

            mc_str = f"${results[t]['market_cap']/1e9:.1f}B" if results[t]['market_cap'] > 1e9 else f"${results[t]['market_cap']/1e6:.0f}M"
            print(f"  OK  {t:6s} ${price:>8.2f} {mc_str:>8s}  rev={results[t]['revenue_growth']:>5.1f}%  short={results[t]['short_pct']:>5.1f}%  screens={len(screens_passed)}")

        except Exception as e:
            failed.append(t)

    if failed:
        print(f"\n  Failed ({len(failed)}): {failed[:10]}{'...' if len(failed) > 10 else ''}")
    print(f"  Loaded {len(results)} / {len(top_tickers)} tickers\n")
    return results


# ═══════════════════════════════════════════════════════════════════════
# STEP 3: QUICK-SCORE
# ═══════════════════════════════════════════════════════════════════════

def quick_score(data):
    print("[3/7] Quick-scoring all candidates...")
    scored = []

    for t, s in data.items():
        score = 0
        screens = list(s.get("finviz_screens", []))

        # Bonus for passing multiple Finviz screens
        n_finviz = len(s.get("finviz_screens", []))
        if n_finviz >= 3: score += 3
        elif n_finviz >= 2: score += 2
        elif n_finviz >= 1: score += 1

        peg = s.get("peg_ratio")
        if peg and 0 < peg < 1.0: score += 2; screens.append("peg<1")
        ps = s.get("ps_ratio")
        if ps and 0 < ps < 2.0: score += 1; screens.append("ps<2")
        pe = s.get("pe_ratio")
        if pe and 0 < pe < 12: score += 1; screens.append("pe<12")

        rg = s.get("revenue_growth", 0)
        if rg > 50: score += 3; screens.append("rev_50%+")
        elif rg > 25: score += 2; screens.append("rev_25%+")
        elif rg > 10: score += 1; screens.append("rev_10%+")

        si = s.get("short_pct", 0)
        if si > 20: score += 2; screens.append(f"short_{si:.0f}%")
        elif si > 15: score += 1; screens.append(f"short_{si:.0f}%")

        rsi = s.get("rsi_14")
        if rsi and rsi < 30: score += 2; screens.append(f"RSI_{rsi:.0f}")
        elif rsi and rsi > 80: score += 1; screens.append("RSI_high")

        pct_low = s.get("pct_from_52w_low")
        if pct_low is not None and pct_low < 10: score += 1; screens.append("near_52w_low")

        roe = s.get("roe", 0)
        if roe > 20: score += 1; screens.append(f"ROE_{roe:.0f}%")

        fcf = s.get("fcf", 0)
        mc = s.get("market_cap", 1)
        if fcf and mc and mc > 0 and (fcf / mc) > 0.08:
            score += 1; screens.append("high_FCF_yield")

        ed = s.get("earnings_date")
        if ed:
            try:
                days = (datetime.strptime(ed, "%Y-%m-%d").date() - date.today()).days
                if 0 <= days <= 14: score += 1; screens.append(f"earnings_{days}d")
            except: pass

        scored.append({"ticker": t, "score": score, "screens": screens, "data": s})

    scored.sort(key=lambda x: x["score"], reverse=True)

    print(f"\n  TOP 25 CANDIDATES:")
    print(f"  {'TICKER':<8} {'PRICE':>8} {'MKT CAP':>9} {'SCORE':>5}  SCREENS")
    print("  " + "-" * 80)
    for c in scored[:25]:
        d = c["data"]
        mc = f"${d['market_cap']/1e9:.1f}B" if d['market_cap'] > 1e9 else f"${d['market_cap']/1e6:.0f}M"
        print(f"  {c['ticker']:<8} ${d['price']:>7.2f} {mc:>9s} {c['score']:>5}  {', '.join(c['screens'][:5])}")

    return scored


# ═══════════════════════════════════════════════════════════════════════
# STEP 4-5: WEB RESEARCH + SWARM COUNCIL (same architecture as v2)
# ═══════════════════════════════════════════════════════════════════════

AGENTS = {
    "Value Investor": {
        "weight": 0.20,
        "prompt": """You are a disciplined value investor (Benjamin Graham / Seth Klarman). Focus on margin of safety, PEG ratio, FCF yield, asset backing. Skeptical of hype. Buy $1 for $0.50.""",
    },
    "Growth Hunter": {
        "weight": 0.15,
        "prompt": """You are a growth investor (Peter Lynch / Ron Baron). Focus on revenue acceleration, TAM expansion, operating leverage. Love pre-profit inflection points — companies about to flip profitable.""",
    },
    "Smart Money": {
        "weight": 0.25,
        "prompt": """You are THE most important analyst. You track insider buying (Form 4), activist 13D filings, short interest, options flow. A CEO buying $1M+ of their own stock is the strongest bullish signal in markets. If research shows insider buying, weight it HEAVILY.""",
    },
    "Contrarian": {
        "weight": 0.15,
        "prompt": """You are a contrarian (Michael Burry). DEFAULT skeptical. Look for accounting red flags, insider SELLING, customer concentration, competitive threats. If everyone is bullish, be cautious. Find what could go WRONG.""",
    },
    "Macro Strategist": {
        "weight": 0.10,
        "prompt": """You are a macro strategist (Druckenmiller). Is this stock in a sector with tailwinds or headwinds? Rate cycle, AI spending, geopolitical risk, sector rotation. Great company + bad macro = bad trade.""",
    },
    "Quant Analyst": {
        "weight": 0.15,
        "prompt": """You are a quant. Value factor, momentum factor, quality factor, short squeeze mechanics. No stories. Numbers only. PEG < 1 + RSI < 30 + insider buying = quantifiable positive expected value.""",
    },
}

STANCE_MAP = {"Strong Buy": 2, "Buy": 1, "Hold": 0, "Sell": -1, "Strong Sell": -2}


def research_stock(client, ticker, d):
    try:
        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=500,
            tools=[{"type": "web_search_20250305", "name": "web_search"}],
            messages=[{"role": "user", "content": f"""Research {ticker} stock (${d['price']}, {d.get('sector','')}, mkt cap ${d.get('market_cap',0)/1e9:.1f}B).
Search for:
1. INSIDER BUYING/SELLING in last 90 days (Form 4 — dollar amounts)
2. ACTIVIST investors (13D filings — Elliott, Irenic, Starboard etc)
3. RECENT CATALYSTS: contracts, partnerships, product launches (last 30 days)
4. ANALYST upgrades/downgrades and price target changes
5. EARNINGS date and any pre-announcements
6. SECTOR momentum — is the sector hot or cold?
Be SPECIFIC with names, dollar amounts, dates. Under 300 words."""}],
        )
        research = ""
        for block in response.content:
            if hasattr(block, "text"):
                research += block.text + "\n"
        return research.strip() if research.strip() else f"No research found for {ticker}."
    except Exception as e:
        return f"Research error for {ticker}: {str(e)[:100]}"


def run_swarm(client, candidates, data):
    top = candidates[:MAX_SWARM_CANDIDATES]
    print(f"\n[4/7] Researching top {len(top)} candidates (web search)...")
    print(f"[5/7] Swarm council voting with full intel...")
    print(f"      {len(AGENTS)} agents x {len(top)} stocks + {len(top)} research calls\n")

    results = []

    for candidate in top:
        ticker = candidate["ticker"]
        d = candidate["data"]
        print(f"  {ticker:6s}:", end="", flush=True)

        # Research
        print(f" research...", end="", flush=True)
        research = research_stock(client, ticker, d)
        print(f" swarm:", end="", flush=True)

        fact_sheet = f"""TICKER: {ticker} | ${d['price']} | Mkt cap ${d.get('market_cap',0)/1e9:.2f}B | {d.get('sector','')}
Valuation: P/E={d.get('pe_ratio','n/a')} | P/S={d.get('ps_ratio','n/a')} | PEG={d.get('peg_ratio','n/a')}
Growth: Rev growth={d.get('revenue_growth',0)}% | Rev TTM=${(d.get('revenue_ttm',0) or 0)/1e9:.2f}B
Margins: Gross={d.get('gross_margin',0)}% | Op={d.get('operating_margin',0)}% | ROE={d.get('roe',0)}%
Balance: D/E={d.get('debt_to_equity','n/a')} | FCF=${(d.get('fcf',0) or 0)/1e6:.0f}M
Tech: RSI={d.get('rsi_14','n/a')} | vs52H={d.get('pct_from_52w_high','n/a')}% | Short={d.get('short_pct',0)}%
Analyst: Target=${d.get('analyst_target','n/a')} | Rating={d.get('analyst_recommendation','')}
Earnings: {d.get('earnings_date','n/a')}
Screens: {', '.join(candidate['screens'][:5])}

=== LIVE WEB RESEARCH ===
{research}"""

        agent_results = []
        for agent_name, agent_cfg in AGENTS.items():
            try:
                response = client.messages.create(
                    model="claude-haiku-4-5-20251001",
                    max_tokens=300,
                    system=agent_cfg["prompt"] + '\nRESPOND JSON ONLY, no backticks: {"stance":"Strong Buy|Buy|Hold|Sell|Strong Sell","conviction":<1-10>,"target":<price or null>,"thesis":"<2 sentences>","risk":"<1 sentence>"}',
                    messages=[{"role": "user", "content": f"Analyze for 6-month trade:\n\n{fact_sheet}"}],
                )
                raw = response.content[0].text.strip()
                raw = raw.replace("```json", "").replace("```JSON", "").replace("```", "").strip()
                bs = raw.find("{")
                be = raw.rfind("}")
                if bs >= 0 and be >= 0: raw = raw[bs:be+1]
                parsed = json.loads(raw)
                if parsed.get("stance") not in STANCE_MAP: parsed["stance"] = "Hold"
                conv = parsed.get("conviction", 5)
                if not isinstance(conv, (int, float)) or conv < 1 or conv > 10: parsed["conviction"] = 5
                agent_results.append({"agent": agent_name, "weight": agent_cfg["weight"], **parsed})
                c = {"Strong Buy":"+","Buy":"+","Hold":"=","Sell":"-","Strong Sell":"-"}
                print(c.get(parsed["stance"],"?"), end="", flush=True)
            except:
                agent_results.append({"agent":agent_name,"weight":agent_cfg["weight"],"stance":"Hold","conviction":5,"target":None,"thesis":"[error]","risk":"error"})
                print("x", end="", flush=True)

        tw = sum(a["weight"] for a in agent_results)
        ws = sum(STANCE_MAP.get(a["stance"],0)*a["weight"] for a in agent_results) / tw
        ac = sum(a.get("conviction",5)*a["weight"] for a in agent_results) / tw
        targets = [a["target"] for a in agent_results if a.get("target") and isinstance(a["target"],(int,float)) and a["target"]>0]
        at = sum(targets)/len(targets) if targets else None
        stances = [STANCE_MAP.get(a["stance"],0) for a in agent_results]
        ms = sum(stances)/len(stances)
        var = sum((s-ms)**2 for s in stances)/len(stances)
        dis = min((var**0.5)/2.0, 1.0)

        if ws >= 1.3: con = "Strong Buy"
        elif ws >= 0.5: con = "Buy"
        elif ws >= -0.5: con = "Hold"
        elif ws >= -1.3: con = "Sell"
        else: con = "Strong Sell"

        up = f"{((at/d['price'])-1)*100:+.0f}%" if at and d["price"] else "n/a"
        results.append({"ticker":ticker,"price":d["price"],"consensus":con,"weighted_stance":round(ws,2),"conviction":round(ac,1),"disagreement":round(dis,2),"target":round(at,2) if at else None,"upside":up,"agents":agent_results,"screens":candidate["screens"],"research":research,"data":d})

        em = {"Strong Buy":"\U0001f7e2","Buy":"\U0001f7e1","Hold":"\u26aa","Sell":"\U0001f7e0","Strong Sell":"\U0001f534"}
        print(f" {em.get(con,'?')} {con:12s} conv={ac:.1f} tgt=${at or 0:.0f} ({up})")

    results.sort(key=lambda x: x["weighted_stance"], reverse=True)
    return results


# ═══════════════════════════════════════════════════════════════════════
# STEP 6-7: REPORT
# ═══════════════════════════════════════════════════════════════════════

def generate_report(swarm_results, total_scanned):
    now = datetime.now()
    lines = []
    lines.append(f"# Alpha Hunter Bot v3 — Full Market Scan Report")
    lines.append(f"**{now:%A, %B %d, %Y at %H:%M}** | Full market scanner + web research\n")
    lines.append(f"Market scanned: ~{total_scanned} stocks via 8 Finviz screens")
    lines.append(f"Detailed analysis: {MAX_DETAILED_TICKERS} candidates | Swarm analyzed: {len(swarm_results)}\n")
    lines.append("---\n")

    lines.append("## Signal summary\n")
    lines.append("| # | Ticker | Price | Mkt Cap | Consensus | Conviction | Target | Upside | Key screens |")
    lines.append("|---|--------|-------|---------|-----------|------------|--------|--------|-------------|")
    for i, r in enumerate(swarm_results, 1):
        tgt = f"${r['target']:.0f}" if r["target"] else "—"
        mc = f"${r['data']['market_cap']/1e9:.1f}B" if r['data']['market_cap']>1e9 else f"${r['data']['market_cap']/1e6:.0f}M"
        lines.append(f"| {i} | **{r['ticker']}** | ${r['price']:.2f} | {mc} | **{r['consensus']}** | {r['conviction']:.1f}/10 | {tgt} | {r['upside']} | {', '.join(r['screens'][:3])} |")
    lines.append("")

    lines.append("---\n## Deep-dive (top 5)\n")
    for r in swarm_results[:5]:
        lines.append(f"### {r['ticker']} — {r['consensus']} (conviction {r['conviction']:.1f}/10)\n")
        rt = r.get("research","n/a")
        if len(rt) > 600: rt = rt[:600] + "..."
        lines.append(f"**Research:** {rt}\n")
        for a in r["agents"]:
            tgt = f"${a['target']:.0f}" if a.get("target") and isinstance(a["target"],(int,float)) else "—"
            lines.append(f"- **{a['agent']}** ({a['weight']:.0%}): {a.get('stance','Hold')} {a.get('conviction',5)}/10 PT={tgt}")
            lines.append(f"  {a.get('thesis','')}")
        lines.append("\n---\n")

    lines.append("## Action items\n")
    buys = [r for r in swarm_results if r["consensus"] in ("Strong Buy","Buy")]
    avoids = [r for r in swarm_results if r["consensus"] in ("Sell","Strong Sell")]
    if buys:
        lines.append("**BUY:**")
        for r in buys:
            lines.append(f"- **{r['ticker']}** ${r['price']:.2f} -> ${r['target'] or '?'} ({r['upside']}) conv={r['conviction']:.1f}")
    if avoids:
        lines.append("\n**AVOID:**")
        for r in avoids:
            lines.append(f"- {r['ticker']} — conv={r['conviction']:.1f}")

    lines.append(f"\n---\n*Alpha Hunter Bot v3 · {now:%Y-%m-%d %H:%M} · full market scan*")
    report = "\n".join(lines)

    reports_dir = Path("data/reports")
    reports_dir.mkdir(parents=True, exist_ok=True)
    fn = f"{now:%Y%m%d_%H%M}_v3_fullscan.md"
    (reports_dir / fn).write_text(report)
    print(f"\n[7/7] Report saved to data/reports/{fn}")

    print("\n" + "=" * 70)
    print("  ALPHA HUNTER BOT v3 — TODAY'S SIGNALS (full market scan)")
    print("=" * 70)
    for i, r in enumerate(swarm_results, 1):
        em = {"Strong Buy":"\U0001f7e2","Buy":"\U0001f7e1","Hold":"\u26aa","Sell":"\U0001f7e0","Strong Sell":"\U0001f534"}
        tgt = f"-> ${r['target']:.0f} ({r['upside']})" if r["target"] else ""
        print(f"  {i:2d}. {em.get(r['consensus'],'?')} {r['ticker']:6s} ${r['price']:>8.2f} {r['consensus']:12s} conv={r['conviction']:.1f} {tgt}")
    print("=" * 70)
    return report


# ═══════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════

async def main():
    t0 = time.time()
    print("=" * 70)
    print("  ALPHA HUNTER BOT v3 — FULL MARKET SCAN")
    print(f"  {datetime.now():%A, %B %d, %Y at %H:%M}")
    print("=" * 70)

    client = anthropic.Anthropic(api_key=ANTHROPIC_KEY)

    # Step 1: Scan full market
    ranked = scan_full_market()
    total_scanned = len(ranked)

    # Step 2: Detailed data on top candidates
    data = fetch_detailed_data(ranked)
    if not data:
        print("ERROR: No data fetched.")
        return

    # Step 3: Quick-score
    scored = quick_score(data)

    # Steps 4-5: Research + Swarm
    swarm_results = run_swarm(client, scored, data)

    # Steps 6-7: Report
    report = generate_report(swarm_results, total_scanned)

    elapsed = time.time() - t0
    est_cost = (MAX_SWARM_CANDIDATES * 0.02) + (MAX_SWARM_CANDIDATES * len(AGENTS) * 0.001)
    print(f"\nDone in {elapsed/60:.1f} minutes")
    print(f"Cost estimate: ~${est_cost:.2f}")


if __name__ == "__main__":
    asyncio.run(main())
