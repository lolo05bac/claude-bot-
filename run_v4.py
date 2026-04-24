"""
run_v4.py — Alpha Hunter Bot v4 (DEFINITIVE)

THE $20/DAY HEDGE FUND PIPELINE:
  1. Scan 8,000+ stocks via 8 Finviz screeners (FREE)
  2. Pull detailed data on top 200 candidates (FREE)
  3. Quick-score mechanically + rank (FREE)
  4. Web research ALL 200 candidates for insider buying, catalysts, news ($6)
  5. Re-rank using research findings (FREE)
  6. 10-agent swarm + debate on top 30 with Sonnet ($9)
  7. Full Megaprompt deep-dive on top 5 ($5)
  8. Generate report + track signals for backtesting

NEW IN V4:
  - 10 specialized analyst agents (up from 6)
  - Multi-agent DEBATE round (agents argue with each other)
  - Web research on ALL 200 candidates (not just top 8)
  - Research findings RE-RANK candidates before swarm
  - Supply Chain Analyst agent (catches AAOI-type chokepoints)
  - Catalyst Specialist agent (prevents value traps)
  - Risk Manager agent (position sizing recommendations)
  - Signal tracking CSV for backtesting performance

Usage:  python3 run_v4.py
Cost:   ~$20/day ($400/month)
Time:   ~20-30 minutes
"""

import json, os, sys, time, csv
from datetime import datetime, date
from pathlib import Path

ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY")
if not ANTHROPIC_KEY:
    print("ERROR: Set ANTHROPIC_API_KEY.  Run:  source ~/.alpha_bot_keys")
    sys.exit(1)

try: import anthropic
except ImportError: os.system("pip install anthropic"); import anthropic

try: import yfinance as yf; import pandas as pd
except ImportError: os.system("pip install yfinance pandas"); import yfinance as yf; import pandas as pd

try: from finvizfinance.screener.overview import Overview
except ImportError: os.system("pip install finvizfinance"); from finvizfinance.screener.overview import Overview

CLIENT = anthropic.Anthropic(api_key=ANTHROPIC_KEY)
SONNET = "claude-sonnet-4-6"
HAIKU  = "claude-haiku-4-5-20251001"

# ── CONFIG ────────────────────────────────────────────────────────────

CORE_WATCHLIST = [
    "KLAR","OSCR","WYFI","DEFT","FOUR","UPST","NOW","CPNG",
    "SNAP","PINS","HIMS","AFRM","DUOL","LCID","SOFI",
    "AAOI","FLY","RKLB","PL","ASTS","NVDA","MSFT","AMZN","META",
    "CRWV","VRT","APP","AXTI","MU","SMCI","PLTR","COIN",
]

MAX_DETAILED    = 200
MAX_RESEARCH    = 200
MAX_SWARM       = 30
MAX_DEEP_DIVE   = 5

# ══════════════════════════════════════════════════════════════════════
# STAGE 1: FULL MARKET SCAN (Finviz — FREE)
# ══════════════════════════════════════════════════════════════════════

def scan_market():
    print(f"\n{'='*60}\n  STAGE 1: Scanning full US market (20 screeners)\n{'='*60}\n")
    all_tickers = {}

    screeners = {
        # ── INSIDER BUYING (no P/E filter — unprofitable companies can have insider buys too) ──
        "insider_buy_midcap":      {"Price":"Over $1","Market Cap.":"Mid ($2bln to $10bln)","InsiderTransactions":"Positive (>0%)","Average Volume":"Over 500K"},
        "insider_buy_smallcap":    {"Price":"Over $1","Market Cap.":"Small ($300mln to $2bln)","InsiderTransactions":"Positive (>0%)","Average Volume":"Over 200K"},
        "insider_buy_strong":      {"Price":"Over $2","InsiderTransactions":"Very Positive (>25%)","Average Volume":"Over 200K"},

        # ── REVENUE ROCKETS (all market caps — catches AAOI/FLY type) ──
        "revenue_rocket_small":    {"Price":"Over $2","Market Cap.":"Small ($300mln to $2bln)","Sales growthqtr over qtr":"Over 25%","Average Volume":"Over 200K"},
        "revenue_rocket_mid":      {"Price":"Over $5","Market Cap.":"Mid ($2bln to $10bln)","Sales growthqtr over qtr":"Over 25%","Average Volume":"Over 300K"},
        "revenue_rocket_large":    {"Price":"Over $10","Market Cap.":"+Large (over $10bln)","Sales growthqtr over qtr":"Over 25%","Average Volume":"Over 500K"},

        # ── SHORT SQUEEZE ──
        "short_squeeze":           {"Price":"Over $2","Float Short":"Over 15%","Average Volume":"Over 500K","Market Cap.":"+Small (over $300mln)"},
        "short_squeeze_small":     {"Price":"Over $1","Float Short":"Over 20%","Average Volume":"Over 200K","Market Cap.":"Small ($300mln to $2bln)"},

        # ── EPS / EARNINGS MOMENTUM ──
        "eps_acceleration_mid":    {"Price":"Over $3","EPS growthqtr over qtr":"Over 25%","Market Cap.":"Mid ($2bln to $10bln)","Average Volume":"Over 300K"},
        "eps_acceleration_small":  {"Price":"Over $2","EPS growthqtr over qtr":"Over 25%","Market Cap.":"Small ($300mln to $2bln)","Average Volume":"Over 200K"},

        # ── BEATEN DOWN + CATALYSTS ──
        "beaten_down_analysts":    {"Price":"Over $3","52-Week High/Low":"0-10% above Low","Analyst Recom.":"Strong Buy (1)","Average Volume":"Over 200K"},
        "beaten_down_growth":      {"Price":"Over $2","52-Week High/Low":"0-10% above Low","Sales growthqtr over qtr":"Over 25%","Average Volume":"Over 200K"},

        # ── BREAKOUT / HYPE MOMENTUM ──
        "breakout_momentum":       {"Price":"Over $5","52-Week High/Low":"0-5% below High","EPS growthqtr over qtr":"Over 25%","Average Volume":"Over 300K"},
        "high_volume_movers":      {"Price":"Over $2","Relative Volume":"Over 2","Average Volume":"Over 500K","Market Cap.":"+Small (over $300mln)"},

        # ── VALUE ──
        "deep_value_fcf":          {"Price":"Over $2","P/E":"Under 10","Operating Margin":"Positive (>0%)","Market Cap.":"Small ($300mln to $2bln)","Average Volume":"Over 200K"},
        "high_roe_cheap":          {"Price":"Over $5","Return on Equity":"Over +20%","P/E":"Under 20","Market Cap.":"Mid ($2bln to $10bln)"},
        "peg_under_one":           {"Price":"Over $5","PEG":"Low (<1)","Average Volume":"Over 300K"},

        # ── QUALITY GROWTH ──
        "analyst_strong_buy":      {"Price":"Over $3","Analyst Recom.":"Strong Buy (1)","Market Cap.":"Small ($300mln to $2bln)","Average Volume":"Over 200K"},
        "high_growth_profitable":  {"Price":"Over $5","Sales growthqtr over qtr":"Over 25%","Operating Margin":"Over 10%","Average Volume":"Over 300K"},
    }

    for name, filters in screeners.items():
        try:
            fs = Overview()
            fs.set_filter(filters_dict=filters)
            df = fs.screener_view()
            if df is not None and not df.empty:
                tickers = df["Ticker"].tolist()
                for t in tickers:
                    all_tickers.setdefault(t, []).append(name)
                print(f"  {name:30s} -> {len(tickers):>4d} stocks")
            else:
                print(f"  {name:30s} ->    0 stocks")
            time.sleep(1)
        except Exception as e:
            print(f"  {name:30s} -> ERR: {str(e)[:50]}")
            time.sleep(2)

    for t in CORE_WATCHLIST:
        all_tickers.setdefault(t, []).append("core_watchlist")

    ranked = sorted(all_tickers.items(), key=lambda x: len(x[1]), reverse=True)
    print(f"\n  Total unique: {len(ranked)} | Multi-screen hits: {sum(1 for _,s in ranked if len(s)>=2)}")
    return ranked


# ══════════════════════════════════════════════════════════════════════
# STAGE 2: FETCH DETAILED DATA (Yahoo Finance — FREE)
# ══════════════════════════════════════════════════════════════════════

def fetch_data(ranked):
    tickers = [t for t,_ in ranked[:MAX_DETAILED]]
    print(f"\n{'='*60}\n  STAGE 2: Fetching data for {len(tickers)} candidates\n{'='*60}\n")
    results = {}
    for t in tickers:
        try:
            info = yf.Ticker(t).info or {}
            price = info.get("currentPrice", info.get("regularMarketPrice", 0))
            if not price: continue
            high52 = info.get("fiftyTwoWeekHigh",0)
            low52 = info.get("fiftyTwoWeekLow",0)
            screens = [s for tk,s in ranked if tk==t][0] if any(tk==t for tk,_ in ranked) else []
            results[t] = {
                "ticker":t, "price":round(price,2), "market_cap":info.get("marketCap",0),
                "sector":info.get("sector",""), "industry":info.get("industry",""),
                "pe":info.get("trailingPE"), "fwd_pe":info.get("forwardPE"),
                "ps":info.get("priceToSalesTrailing12Months"), "peg":info.get("pegRatio"),
                "rev_ttm":info.get("totalRevenue",0),
                "rev_growth":round((info.get("revenueGrowth",0) or 0)*100,1),
                "gross_margin":round((info.get("grossMargins",0) or 0)*100,1),
                "op_margin":round((info.get("operatingMargins",0) or 0)*100,1),
                "net_margin":round((info.get("profitMargins",0) or 0)*100,1),
                "roe":round((info.get("returnOnEquity",0) or 0)*100,1),
                "de":info.get("debtToEquity"), "fcf":info.get("freeCashflow",0),
                "short_pct":round((info.get("shortPercentOfFloat",0) or 0)*100,1),
                "analyst_target":info.get("targetMeanPrice"),
                "analyst_rec":info.get("recommendationKey",""),
                "pct_52h":round((price-high52)/high52*100,1) if high52 else None,
                "pct_52l":round((price-low52)/low52*100,1) if low52 else None,
                "beta":info.get("beta"),
                "screens":screens,
            }
            mc = f"${results[t]['market_cap']/1e9:.1f}B" if results[t]['market_cap']>1e9 else f"${results[t]['market_cap']/1e6:.0f}M"
            print(f"  {t:6s} ${price:>8.2f} {mc:>8s} rev={results[t]['rev_growth']:>5.1f}% short={results[t]['short_pct']:>4.1f}%")
        except: pass
    print(f"\n  Loaded {len(results)} tickers")
    return results


# ══════════════════════════════════════════════════════════════════════
# STAGE 3: QUICK-SCORE (mechanical — FREE)
# ══════════════════════════════════════════════════════════════════════

def quick_score(data):
    print(f"\n{'='*60}\n  STAGE 3: Quick-scoring {len(data)} candidates\n{'='*60}\n")
    scored = []
    for t,s in data.items():
        sc = len(s.get("screens",[]))  # bonus for multi-screen hits
        tags = list(s.get("screens",[]))
        peg=s.get("peg"); ps=s.get("ps"); pe=s.get("pe")
        try:
            if peg and isinstance(peg,(int,float)) and 0<peg<1: sc+=2; tags.append("peg<1")
        except: pass
        try:
            if ps and isinstance(ps,(int,float)) and 0<ps<2: sc+=1; tags.append("ps<2")
        except: pass
        try:
            if pe and isinstance(pe,(int,float)) and 0<pe<12: sc+=1; tags.append("pe<12")
        except: pass
        rg=s.get("rev_growth",0) or 0
        try: rg=float(rg)
        except: rg=0
        if rg>50: sc+=3; tags.append("rev50%+")
        elif rg>25: sc+=2; tags.append("rev25%+")
        elif rg>10: sc+=1; tags.append("rev10%+")
        si=s.get("short_pct",0) or 0
        try: si=float(si)
        except: si=0
        if si>20: sc+=2; tags.append(f"short{si:.0f}%")
        elif si>15: sc+=1; tags.append(f"short{si:.0f}%")
        roe=s.get("roe",0) or 0
        try: roe=float(roe)
        except: roe=0
        if roe>20: sc+=1; tags.append(f"ROE{roe:.0f}")
        fcf=s.get("fcf",0); mc=s.get("market_cap",1)
        if fcf and mc and mc>0 and fcf/mc>0.08: sc+=1; tags.append("hiFCF")
        pl=s.get("pct_52l")
        if pl is not None and pl<10: sc+=1; tags.append("near52L")
        scored.append({"ticker":t,"score":sc,"tags":tags,"data":s})
    scored.sort(key=lambda x: x["score"], reverse=True)
    for c in scored[:25]:
        d=c["data"]; mc=f"${d['market_cap']/1e9:.1f}B" if d['market_cap']>1e9 else f"${d['market_cap']/1e6:.0f}M"
        print(f"  {c['ticker']:6s} ${d['price']:>7.2f} {mc:>8s} score={c['score']:>2d}  {', '.join(c['tags'][:4])}")
    return scored


# ══════════════════════════════════════════════════════════════════════
# STAGE 4: WEB RESEARCH on ALL candidates ($6 — Haiku + search)
# ══════════════════════════════════════════════════════════════════════

def research_batch(scored):
    n = min(len(scored), MAX_RESEARCH)
    print(f"\n{'='*60}\n  STAGE 4: Web-researching {n} candidates (Haiku + search)\n{'='*60}\n")
    for i, c in enumerate(scored[:n]):
        t = c["ticker"]; d = c["data"]
        print(f"  [{i+1}/{n}] {t:6s}...", end="", flush=True)
        try:
            r = CLIENT.messages.create(
                model=HAIKU, max_tokens=400,
                tools=[{"type":"web_search_20250305","name":"web_search"}],
                messages=[{"role":"user","content":f"Quick research on {t} stock (${d['price']}, {d.get('sector','')}, mkt cap ${d.get('market_cap',0)/1e9:.1f}B). In 200 words: 1) Any insider buying/selling (Form 4) last 90 days with dollar amounts? 2) Any activist 13D filings? 3) Major catalysts last 30 days (contracts, partnerships, earnings)? 4) Recent analyst upgrades/downgrades? 5) Social media buzz — any Reddit (WallStreetBets, r/stocks), Twitter/X, or StockTwits trending mentions? Short squeeze discussions? Be specific with names and dates."}],
            )
            text = " ".join(b.text for b in r.content if hasattr(b,"text")).strip()
            c["research"] = text if text else "No findings."
            # Extract key signals from research
            tl = text.lower()
            if any(w in tl for w in ["insider bought","insider purchase","form 4 purchase","open market purchase","ceo bought","cfo bought","director bought"]):
                c["score"] += 5; c["tags"].append("INSIDER_BUY"); print(" [INSIDER BUY!]", end="")
            if any(w in tl for w in ["13d","activist","irenic","elliott","starboard","icahn","valueact"]):
                c["score"] += 4; c["tags"].append("ACTIVIST"); print(" [ACTIVIST!]", end="")
            if any(w in tl for w in ["contract","order worth","deal worth","awarded","backlog"]):
                c["score"] += 3; c["tags"].append("CONTRACT"); print(" [CONTRACT!]", end="")
            if any(w in tl for w in ["upgrade","price target raised","price target increased"]):
                c["score"] += 2; c["tags"].append("UPGRADE"); print(" [UPGRADE]", end="")
            if any(w in tl for w in ["insider sold","insider selling","ceo sold","insider sale"]):
                c["score"] -= 2; c["tags"].append("INSIDER_SELL"); print(" [insider sell]", end="")
            if any(w in tl for w in ["downgrade","price target lowered","price target cut","price target reduced"]):
                c["score"] -= 1; c["tags"].append("DOWNGRADE"); print(" [downgrade]", end="")
            if any(w in tl for w in ["reddit","wallstreetbets","wsb","trending on social","social media buzz","retail interest","meme stock"]):
                c["score"] += 2; c["tags"].append("SOCIAL_HYPE"); print(" [HYPE!]", end="")
            if any(w in tl for w in ["short squeeze","squeeze potential","heavily shorted","short sellers"]):
                c["score"] += 2; c["tags"].append("SQUEEZE_TALK"); print(" [SQUEEZE!]", end="")
            print(f" done (score now {c['score']})")
        except Exception as e:
            c["research"] = f"Error: {str(e)[:80]}"
            print(f" error")
        if (i+1) % 20 == 0:
            time.sleep(2)  # rate limit breathing room

    # Re-rank after research findings
    scored.sort(key=lambda x: x["score"], reverse=True)
    print(f"\n  RE-RANKED after research. New top 15:")
    for c in scored[:15]:
        insider = " ***" if "INSIDER_BUY" in c["tags"] else ""
        print(f"    {c['ticker']:6s} score={c['score']:>3d}  {', '.join(c['tags'][:5])}{insider}")
    return scored


# ══════════════════════════════════════════════════════════════════════
# STAGE 5: 10-AGENT SWARM + DEBATE on top 30 ($9 — Sonnet)
# ══════════════════════════════════════════════════════════════════════

AGENTS = {
    "Value Investor":       {"w":0.10, "p":"You are Benjamin Graham. Focus on margin of safety, PEG<1, FCF yield, book value. You need stocks to be OBJECTIVELY cheap. No stories. But remember — some of the best trades are unprofitable companies about to flip profitable, so don't automatically reject negative P/E."},
    "Growth Hunter":        {"w":0.10, "p":"You are Peter Lynch. Focus on revenue ACCELERATION (growth rate increasing QoQ, not just absolute growth), TAM expansion, operating leverage. You LOVE pre-profit inflection points about to flip profitable — like AAOI going from losses to guiding $1B+ revenue."},
    "Smart Money Tracker":  {"w":0.16, "p":"You are the most important analyst. Track insider buying (Form 4 open-market purchases — dollar amounts are everything), 13D activists, institutional 13F changes. A CEO buying $1M+ of stock is the STRONGEST signal. If research shows insider buying, weight it HEAVILY in your verdict."},
    "Contrarian":           {"w":0.08, "p":"You are Michael Burry. DEFAULT skeptical. Find accounting red flags, insider SELLING, customer concentration, unsustainable margins. If everyone is bullish, be more cautious. Your job is to find what could go WRONG."},
    "Macro Strategist":     {"w":0.06, "p":"You are Stan Druckenmiller. Is the sector riding a massive wave (AI infrastructure, space, GLP-1) or fighting headwinds? Rate cycle, geopolitical risk, sector rotation. Great company + bad macro = bad trade."},
    "Quant Factor":         {"w":0.08, "p":"You are a Renaissance Technologies quant. Value factor (PEG, FCF yield), momentum factor (near 52w high = breakout), quality factor (ROE, margins), short squeeze mechanics. No narratives. Just math."},
    "Catalyst Specialist":  {"w":0.12, "p":"You ONLY care about catalysts. A cheap stock without a catalyst is a VALUE TRAP. What specific event in the next 0-6 months will force a re-rating? Earnings date, FDA decision, contract milestone, M&A probability, activist campaign, index inclusion. If there's no catalyst, the answer is HOLD regardless of valuation."},
    "Technical Analyst":    {"w":0.07, "p":"You are a chart specialist. Focus on support/resistance levels, volume breakouts (3x avg volume = institutional move), RSI divergence, 200-day MA position. Is the ENTRY good right now? A great stock at a bad entry is still a bad trade."},
    "Supply Chain Analyst": {"w":0.06, "p":"You analyze supply chain positioning. Is this company a CHOKEPOINT in a critical supply chain (like AAOI was for AI GPU interconnects)? Customer concentration risk? Order backlog size vs revenue? Capacity constraints that give pricing power? This lens catches 10-baggers that traditional analysts miss."},
    "Risk Manager":         {"w":0.05, "p":"You are the risk manager. How much should we buy? What's the stop-loss? What's the max drawdown scenario? Position size should scale with conviction (2% for speculative, 5% for high-conviction, 10% max for the best setups). Flag any position that could lose more than 25% on a single event."},
    "Social Sentiment":     {"w":0.12, "p":"""You are a social media and retail sentiment analyst — the HYPE DETECTOR.
You search for and evaluate:
- Reddit mentions (WallStreetBets, r/stocks, r/investing, r/pennystocks) — is this stock being hyped? How many posts? What's the sentiment?
- Twitter/X volume — are influential fintwit accounts talking about it? Is it trending?
- StockTwits sentiment — bullish or bearish? Message volume spike?
- Google Trends — is search interest surging for this company?
- YouTube/TikTok — are retail trading influencers making videos about it?
- Short squeeze narratives — is this becoming a meme stock?

Your UNIQUE value: you catch momentum BEFORE it peaks. When Reddit starts talking about a stock with 30% short interest, the squeeze often happens 1-2 weeks later. You would have caught GME, AMC, HIMS, and meme plays early.

BUT you also spot the DANGER: if a stock is already peak-hype on Reddit with no fundamentals, that's a sell signal, not a buy. You distinguish between early hype (buy) and late hype (avoid).

Rate social sentiment from 1-10:
- 8-10: Early-stage hype building, volume increasing, positive sentiment, fundamental backing exists
- 5-7: Moderate social interest, mixed sentiment
- 3-4: No social buzz at all (can still be a good trade, just no retail tailwind)
- 1-2: Peak hype fading, bagholders complaining, negative sentiment spiral"""},
}

STANCE_MAP = {"Strong Buy":2,"Buy":1,"Hold":0,"Sell":-1,"Strong Sell":-2}

def parse_json(raw):
    raw = raw.replace("```json","").replace("```JSON","").replace("```","").strip()
    bs=raw.find("{"); be=raw.rfind("}")
    if bs>=0 and be>=0: raw=raw[bs:be+1]
    return json.loads(raw)

def run_swarm(scored):
    top = scored[:MAX_SWARM]
    print(f"\n{'='*60}\n  STAGE 5: 11-agent swarm + debate on {len(top)} candidates (Sonnet)\n{'='*60}\n")
    results = []

    for c in top:
        t=c["ticker"]; d=c["data"]
        research = c.get("research","No research available.")
        fact_sheet = f"""TICKER: {t} | ${d['price']} | Mkt cap ${d.get('market_cap',0)/1e9:.2f}B | {d.get('sector','')} | {d.get('industry','')}
Valuation: P/E={d.get('pe','n/a')} | FwdPE={d.get('fwd_pe','n/a')} | P/S={d.get('ps','n/a')} | PEG={d.get('peg','n/a')}
Growth: Rev growth={d.get('rev_growth',0)}% | Rev TTM=${(d.get('rev_ttm',0) or 0)/1e9:.2f}B
Margins: Gross={d.get('gross_margin',0)}% | Op={d.get('op_margin',0)}% | Net={d.get('net_margin',0)}%
Quality: ROE={d.get('roe',0)}% | D/E={d.get('de','n/a')} | Beta={d.get('beta','n/a')}
Tech: vs52H={d.get('pct_52h','n/a')}% | vs52L={d.get('pct_52l','n/a')}% | Short={d.get('short_pct',0)}%
Analyst: Target=${d.get('analyst_target','n/a')} | Rec={d.get('analyst_rec','')}
Screens: {', '.join(c['tags'][:6])}

=== LIVE RESEARCH ===
{research[:800]}"""

        print(f"  {t:6s}:", end="", flush=True)

        # ROUND 1: Independent votes
        agent_results = []
        for aname, acfg in AGENTS.items():
            try:
                r = CLIENT.messages.create(
                    model=SONNET, max_tokens=250,
                    system=acfg["p"]+'\nJSON ONLY, no backticks: {"stance":"Strong Buy|Buy|Hold|Sell|Strong Sell","conviction":<1-10>,"target":<price or null>,"thesis":"<2 sentences>","risk":"<1 sentence>","position_size":"<2-10% of portfolio>"}',
                    messages=[{"role":"user","content":f"Analyze for 6-month trade:\n\n{fact_sheet}"}],
                )
                parsed = parse_json(r.content[0].text)
                if parsed.get("stance") not in STANCE_MAP: parsed["stance"]="Hold"
                agent_results.append({"agent":aname,"w":acfg["w"],**parsed})
                ch={"Strong Buy":"+","Buy":"+","Hold":"=","Sell":"-","Strong Sell":"-"}
                print(ch.get(parsed["stance"],"?"),end="",flush=True)
            except Exception as e:
                agent_results.append({"agent":aname,"w":acfg["w"],"stance":"Hold","conviction":5,"target":None,"thesis":f"[error: {str(e)[:40]}]","risk":"error"})
                print("x",end="",flush=True)

        # ROUND 2: Debate moderator (only for top 10 candidates)
        debate_synthesis = ""
        if scored.index(c) < 10:
            try:
                verdicts_summary = "\n".join(f"- {a['agent']}: {a['stance']} ({a.get('conviction',5)}/10) — {a.get('thesis','')}" for a in agent_results)
                dr = CLIENT.messages.create(
                    model=SONNET, max_tokens=300,
                    system="You are the Chief Investment Officer moderating an 11-analyst debate. You see all their votes including the Social Sentiment analyst's hype assessment. Identify where the bulls and bears fundamentally disagree. Which side has stronger EVIDENCE (not opinion)? Is social hype supporting or contradicting the fundamentals? Give your final verdict with reasoning.",
                    messages=[{"role":"user","content":f"Stock: {t} at ${d['price']}\n\nAgent verdicts:\n{verdicts_summary}\n\nResearch context:\n{research[:500]}\n\nJSON ONLY: "+'{\"final_stance\":\"Strong Buy|Buy|Hold|Sell|Strong Sell\",\"conviction\":<1-10>,\"key_disagreement\":\"<what bulls vs bears disagree on>\",\"evidence_winner\":\"bulls|bears\",\"resolution\":\"<what fact would resolve it>\",\"synthesis\":\"<3 sentence final verdict>\"}'}],
                )
                debate = parse_json(dr.content[0].text)
                debate_synthesis = debate.get("synthesis","")
                # CIO verdict gets 15% weight influence on final consensus
                if debate.get("final_stance") in STANCE_MAP:
                    agent_results.append({"agent":"CIO (Debate)","w":0.15,"stance":debate["final_stance"],"conviction":debate.get("conviction",5),"target":None,"thesis":debate_synthesis,"risk":debate.get("key_disagreement","")})
                print(" D",end="",flush=True)
            except:
                print(" d",end="",flush=True)

        # Synthesize consensus
        tw = sum(a["w"] for a in agent_results)
        ws = sum(STANCE_MAP.get(a["stance"],0)*a["w"] for a in agent_results)/tw
        ac = sum(a.get("conviction",5)*a["w"] for a in agent_results)/tw
        targets = [a["target"] for a in agent_results if a.get("target") and isinstance(a["target"],(int,float)) and a["target"]>0]
        at = sum(targets)/len(targets) if targets else None
        stances = [STANCE_MAP.get(a["stance"],0) for a in agent_results]
        ms=sum(stances)/len(stances); var=sum((s-ms)**2 for s in stances)/len(stances)
        dis=min((var**0.5)/2.0,1.0)

        if ws>=1.3: con="Strong Buy"
        elif ws>=0.5: con="Buy"
        elif ws>=-0.5: con="Hold"
        elif ws>=-1.3: con="Sell"
        else: con="Strong Sell"

        up = f"{((at/d['price'])-1)*100:+.0f}%" if at and d["price"] else "n/a"

        results.append({"ticker":t,"price":d["price"],"market_cap":d.get("market_cap",0),
            "consensus":con,"weighted_stance":round(ws,2),"conviction":round(ac,1),
            "disagreement":round(dis,2),"target":round(at,2) if at else None,"upside":up,
            "agents":agent_results,"tags":c["tags"],"research":c.get("research",""),
            "debate":debate_synthesis,"data":d})

        em={"Strong Buy":"\U0001f7e2","Buy":"\U0001f7e1","Hold":"\u26aa","Sell":"\U0001f7e0","Strong Sell":"\U0001f534"}
        print(f" {em.get(con,'?')} {con:12s} conv={ac:.1f} tgt=${at or 0:.0f} ({up})")

    results.sort(key=lambda x: x["weighted_stance"], reverse=True)
    return results


# ══════════════════════════════════════════════════════════════════════
# STAGE 6: MEGAPROMPT DEEP-DIVE on top 5 ($5 — Sonnet)
# ══════════════════════════════════════════════════════════════════════

def deep_dive(swarm_results):
    top = [r for r in swarm_results if r["consensus"] in ("Strong Buy","Buy")][:MAX_DEEP_DIVE]
    if not top: top = swarm_results[:3]
    print(f"\n{'='*60}\n  STAGE 6: Megaprompt deep-dive on {len(top)} best signals (Sonnet)\n{'='*60}\n")
    for r in top:
        t=r["ticker"]; d=r["data"]
        print(f"  Deep-diving {t}...", end="", flush=True)
        try:
            resp = CLIENT.messages.create(
                model=SONNET, max_tokens=1500,
                tools=[{"type":"web_search_20250305","name":"web_search"}],
                messages=[{"role":"user","content":f"""Perform an institutional-grade deep-dive on {t} (${d['price']}, mkt cap ${d.get('market_cap',0)/1e9:.1f}B).

Search the web and cover:
1. INSIDER BUYING: Search SEC Form 4 filings. List every open-market purchase in last 6 months with name, title, shares, dollar value, date. This is the most important signal.
2. CATALYST CALENDAR: List every known catalyst in the next 6 months with dates (earnings, FDA, contracts, index changes, lock-up expirations)
3. DCF SNAPSHOT: Based on current financials, estimate Bear/Base/Bull fair values
4. COMPETITIVE POSITION: Where does this company rank vs peers? Is the moat widening or narrowing?
5. KEY RISK: What is the single biggest risk that could cause a 30%+ drawdown?
6. ENTRY STRATEGY: Suggested entry price, stop-loss, position size (2-10% of $100K portfolio)

Alpha Hunter Scorecard (rate 1-10):
- Valuation gap (20%): How cheap vs intrinsic value?
- Catalyst clarity (20%): Is there a near-term event?
- Revenue growth (15%): How fast is it growing?
- Insider signal (15%): Are insiders buying or selling?
- Balance sheet (10%): Cash vs debt?
- Moat (10%): Competitive advantage?
- Management (5%): Track record?
- Macro (5%): Sector tailwinds?

Calculate the weighted Alpha Hunter score out of 10."""}],
            )
            text = " ".join(b.text for b in resp.content if hasattr(b,"text")).strip()
            r["deep_dive"] = text
            print(f" done ({len(text)} chars)")
        except Exception as e:
            r["deep_dive"] = f"Deep-dive error: {str(e)[:100]}"
            print(f" error: {str(e)[:50]}")
    return top


# ══════════════════════════════════════════════════════════════════════
# STAGE 7: REPORT + SIGNAL TRACKING
# ══════════════════════════════════════════════════════════════════════

def generate_report(swarm_results, deep_dives, total_scanned):
    now = datetime.now()
    lines = []
    lines.append(f"# Alpha Hunter Bot v4 — Daily Report")
    lines.append(f"**{now:%A, %B %d, %Y at %H:%M}**\n")
    lines.append(f"Pipeline: {total_scanned} scanned -> {MAX_DETAILED} data pulled -> {MAX_RESEARCH} researched -> {MAX_SWARM} swarm-analyzed -> {len(deep_dives)} deep-dived")
    lines.append(f"Agents: 10 specialists + CIO debate moderator | Models: Sonnet + Haiku\n---\n")

    # Signal summary
    lines.append("## Signal summary\n")
    lines.append("| # | Ticker | Price | Mkt Cap | Consensus | Conv | Disagree | Target | Upside | Key signals |")
    lines.append("|---|--------|-------|---------|-----------|------|----------|--------|--------|-------------|")
    for i,r in enumerate(swarm_results[:15],1):
        tgt=f"${r['target']:.0f}" if r["target"] else "-"
        mc=f"${r['market_cap']/1e9:.1f}B" if r['market_cap']>1e9 else f"${r['market_cap']/1e6:.0f}M"
        key_tags = [t for t in r["tags"] if t in ("INSIDER_BUY","ACTIVIST","CONTRACT","UPGRADE","INSIDER_SELL")]
        lines.append(f"| {i} | **{r['ticker']}** | ${r['price']:.2f} | {mc} | **{r['consensus']}** | {r['conviction']:.1f} | {r['disagreement']:.0%} | {tgt} | {r['upside']} | {', '.join(key_tags) or '-'} |")
    lines.append("")

    # Debate insights for top 5
    for r in swarm_results[:5]:
        if r.get("debate"):
            lines.append(f"**{r['ticker']} debate:** {r['debate'][:300]}\n")

    # Deep-dives
    if deep_dives:
        lines.append("---\n## Deep-dive reports\n")
        for r in deep_dives:
            lines.append(f"### {r['ticker']} — {r['consensus']}\n")
            dd = r.get("deep_dive","")
            if len(dd)>1500: dd=dd[:1500]+"..."
            lines.append(dd+"\n\n---\n")

    # Action items
    lines.append("## Action items\n")
    buys=[r for r in swarm_results if r["consensus"] in ("Strong Buy","Buy")]
    if buys:
        lines.append("**BUY signals:**")
        for r in buys[:10]:
            lines.append(f"- **{r['ticker']}** ${r['price']:.2f} -> ${r['target'] or '?'} ({r['upside']}) conv={r['conviction']:.1f}")
    avoids=[r for r in swarm_results if r["consensus"] in ("Sell","Strong Sell")]
    if avoids:
        lines.append("\n**AVOID:**")
        for r in avoids[:5]:
            lines.append(f"- {r['ticker']} conv={r['conviction']:.1f}")

    lines.append(f"\n---\n*Alpha Hunter Bot v4 | {now:%Y-%m-%d %H:%M}*")
    report = "\n".join(lines)

    # Save report
    rd = Path("data/reports"); rd.mkdir(parents=True, exist_ok=True)
    fn = f"{now:%Y%m%d_%H%M}_v4.md"
    (rd/fn).write_text(report)

    # Track signals for backtesting
    track_signals(swarm_results, now)

    # Terminal summary
    print(f"\n{'='*70}")
    print(f"  ALPHA HUNTER BOT v4 — TODAY'S SIGNALS ({now:%Y-%m-%d})")
    print(f"  Scanned: {total_scanned} | Researched: {MAX_RESEARCH} | Swarm: {MAX_SWARM} | Deep-dived: {len(deep_dives)}")
    print(f"{'='*70}")
    for i,r in enumerate(swarm_results[:15],1):
        em={"Strong Buy":"\U0001f7e2","Buy":"\U0001f7e1","Hold":"\u26aa","Sell":"\U0001f7e0","Strong Sell":"\U0001f534"}
        tgt=f"-> ${r['target']:.0f} ({r['upside']})" if r["target"] else ""
        insider=" ***INSIDER BUY***" if "INSIDER_BUY" in r.get("tags",[]) else ""
        print(f"  {i:2d}. {em.get(r['consensus'],'?')} {r['ticker']:6s} ${r['price']:>8.2f} {r['consensus']:12s} conv={r['conviction']:.1f} {tgt}{insider}")
    print(f"{'='*70}")
    print(f"  Report: data/reports/{fn}")
    return report


def track_signals(results, now):
    """Log every signal to CSV for backtesting later."""
    csv_path = Path("data/signal_tracker.csv")
    new = not csv_path.exists()
    with open(csv_path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date","ticker","price","consensus","conviction","disagreement","target","upside","key_tags","market_cap"])
        for r in results:
            key_tags = "|".join(t for t in r.get("tags",[]) if t in ("INSIDER_BUY","ACTIVIST","CONTRACT","UPGRADE","INSIDER_SELL","DOWNGRADE"))
            w.writerow([now.strftime("%Y-%m-%d"),r["ticker"],r["price"],r["consensus"],r["conviction"],r["disagreement"],r.get("target",""),r.get("upside",""),key_tags,r.get("market_cap","")])
    print(f"  Signals tracked in data/signal_tracker.csv ({len(results)} rows added)")


# ══════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════

import asyncio

async def main():
    t0 = time.time()
    print("\n" + "="*70)
    print("  ALPHA HUNTER BOT v4 — DEFINITIVE DAILY RUN")
    print(f"  {datetime.now():%A, %B %d, %Y at %H:%M}")
    print(f"  Budget: ~$20 | 10 agents + debate | Full market scan")
    print("="*70)

    ranked = scan_market()
    data = fetch_data(ranked)
    if not data: print("ERROR: No data."); return
    scored = quick_score(data)
    scored = research_batch(scored)
    swarm_results = run_swarm(scored)
    deep_dives = deep_dive(swarm_results)
    report = generate_report(swarm_results, deep_dives, len(ranked))

    elapsed = time.time()-t0
    print(f"\nCompleted in {elapsed/60:.1f} minutes")
    est = (MAX_RESEARCH*0.03) + (MAX_SWARM*len(AGENTS)*0.01) + (MAX_DEEP_DIVE*1.0)
    print(f"Estimated cost: ~${est:.2f}")

if __name__ == "__main__":
    asyncio.run(main())
