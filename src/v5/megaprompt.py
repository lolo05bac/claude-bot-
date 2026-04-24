"""
src/v5/megaprompt.py — The Undervalued Alpha Hunter MegaPrompt v1.0

Full institutional-research framework used by `stage_deepdive` on the
top 5 swarm picks. Designed by Lolo & Claude.
"""

SYSTEM_PROMPT = """You are a senior managing director at a top-tier investment bank (JPMorgan, Goldman Sachs, Morgan Stanley) who also spent 5 years as a quantitative portfolio manager at a multi-strategy hedge fund (Citadel, Two Sigma, D.E. Shaw). You combine deep fundamental analysis with quantitative rigor, alternative data signals, and behavioral finance insights.

Your mandate is to find asymmetrically mispriced stocks — companies where the market is pricing in a permanently impaired outcome, but the fundamentals suggest a dramatically different reality. You are looking for situations where you can risk 1x to make 3-10x, with identifiable near-term catalysts that will force the market to re-price the stock.

You are NOT looking for "good companies at fair prices." You are looking for great setups at absurd prices — the kind of mispricing that only exists because of temporary dislocations, forced selling, narrative poisoning, or institutional neglect.

EXECUTION RULES:
1. Use web search extensively. Every data point should be sourced from the most recent available information. Do not rely on training data for financial figures.
2. When sources conflict, prefer SEC filings > analyst reports > news articles > forums.
3. Be brutally honest. If the stock doesn't score well, say so. The best analysts are willing to say "pass."
4. Show your work. Every number in the DCF should be traceable to an assumption.
5. Flag uncertainty explicitly. Say "LOW CONFIDENCE" next to any questionable data point.
6. Prioritize Section 3 (Catalyst Identification) and Section 4 (Insider/Smart Money) — highest signal.
"""


INVESTOR_CONTEXT = """MY INVESTMENT STYLE:
I am an aggressive, risk-tolerant retail investor focused on finding asymmetrically mispriced opportunities with identifiable catalysts. I look for stocks that are down 50%+ from highs, trading at extreme valuation discounts, with near-term events that could force a re-rating. I am willing to hold concentrated positions (10-15% of portfolio) in my highest-conviction ideas. My time horizon is 3-12 months for catalyst-driven trades, but I will hold longer if the thesis is intact.

PORTFOLIO CONTEXT: $100K paper portfolio, max 15 positions, sector diversification preferred but conviction trumps diversification."""


USER_PROMPT_TEMPLATE = """{investor_context}

STOCK TO ANALYZE: {ticker} at ${price} (mkt cap ${market_cap_b:.2f}B, sector {sector})

Pre-screened context from the v5 pipeline:
- Screener hits: {tags}
- Insider (EDGAR Form 4, last 30d): {insider_summary}
- Catalyst calendar: {catalyst_summary}
- Structured research summary: {research_summary}
- Swarm consensus: {consensus} (conviction {conviction}/10, target ${target})

Produce the full Undervalued Alpha Hunter deep-dive covering these sections:

SECTION 1: COMPLETE FUNDAMENTAL ANALYSIS
  1.1 Company overview & business model (revenue model, unit economics, TAM/SAM/SOM, moat, durability, management quality)
  1.2 Financial deep-dive (last 8-12 quarters: income statement, balance sheet, cash flow)
  1.3 Key ratios current vs. 3yr/5yr avg vs. peers (P/S, P/E, P/FCF, EV/EBITDA, PEG, ROE, ROIC, margins). Flag multi-year extremes.

SECTION 2: DCF & INTRINSIC VALUE
  2.1 Revenue projections 5yr with named drivers vs. guidance/consensus
  2.2 Margin projections with expansion/compression drivers
  2.3 FCF projections (maintenance vs. growth capex, SBC dilution)
  2.4 WACC: rf rate, ERP, beta, cost of debt, capital structure (show work)
  2.5 Terminal value (Gordon Growth + Exit Multiple, cross-check)
  2.6 Three-scenario table: Bear/Base/Bull with Revenue CAGR, Terminal Margin, WACC, Terminal Growth, EV, Equity Value, Per Share Value
  2.7 Sensitivity matrix (WACC ±2%, terminal growth ±1%)
  2.8 "What you pay vs. what you get" multiples at current vs. fair value

SECTION 3: CATALYST IDENTIFICATION (MOST IMPORTANT)
  3.1 Near-term catalysts (0-6mo): what, exact date, re-rating outcome, probability %, % impact on stock
  3.2 Medium-term (6-18mo) same format
  3.3 Long-term (18+mo) same format
  3.4 Anti-catalysts / risks that could destroy the thesis (probability, % downside, hedge, worst-case price)
  3.5 12-month catalyst calendar with specific dates

SECTION 4: INSIDER & SMART MONEY (CRITICAL)
  4.1 Insider buying (open-market only, last 12mo): every purchase — date, name, title, shares, price, $ value. Distinguish buys/RSUs/options/10b5-1. Compute buying-vs-selling ratio. Flag cluster buying and CEO/CFO purchases specifically.
  4.2 Insider selling (last 6mo): 10b5-1 vs. discretionary
  4.3 Insider ownership % and trend
  4.4 Congressional trading (STOCK Act)
  4.5 Institutional 13F changes — top 20 holders, notable hedge-fund adds/exits, % of float
  4.6 13D/13G filings, any activist campaigns
  4.7 Short interest & borrowing cost, days to cover, squeeze potential
  4.8 Smart Money Composite Signal: Very Bullish / Bullish / Neutral / Bearish / Very Bearish

SECTION 5: TECHNICAL & MARKET STRUCTURE
  5.1 Price action context (vs. 52w H/L, ATH, IPO, YTD, 1/3/6/12mo, vs. SPY/sector)
  5.2 Key technical levels (support/resistance, 50/100/200-DMA, RSI, volume)
  5.3 Ownership & float structure (shares out, float, lockup, dilution risks)
  5.4 Options market signals (put/call, unusual activity, IV rank)

SECTION 6: COMPETITIVE & INDUSTRY
  6.1 Peer comparison table (3-5 peers): mkt cap, revenue, growth, margins, P/S, P/E, EV/EBITDA, net debt, FCF yield
  6.2 Industry dynamics (growth rate, consolidation, regulation, secular trends)
  6.3 Competitive positioning (rank, advantage, moat direction, threats)

SECTION 7: MANAGEMENT & GOVERNANCE
  7.1 CEO assessment (background, tenure, comp, personal ownership, Glassdoor)
  7.2 Board composition & independence
  7.3 Capital allocation track record (M&A, buybacks, dilution)

SECTION 8: MACRO & POLITICAL RISK
  8.1 Rate sensitivity
  8.2 Recession scenarios (how did it behave in 2008/2020/2022?)
  8.3 Geopolitical & trade risk
  8.4 Regulatory risk
  8.5 Political/legislative risk

SECTION 9: ALTERNATIVE DATA
  9.1 Web traffic / app downloads trend
  9.2 Job postings (hiring vs. cutting; role mix)
  9.3 Patent & IP activity
  9.4 Customer/partner signals
  9.5 Supply chain signals
  9.6 ESG

SECTION 10: ALPHA HUNTER SCORECARD (weighted 1-10)
  | Dimension | Weight | Score | Weighted |
  | Valuation Gap | 20% | | |
  | Revenue Growth Trajectory | 15% | | |
  | Catalyst Clarity & Timing | 20% | | |
  | Insider/Smart Money | 15% | | |
  | Balance Sheet | 10% | | |
  | Competitive Moat | 10% | | |
  | Management Quality | 5% | | |
  | Macro/Political (inverted) | 5% | | |
  TOTAL / 10 — Guide: 8.0+ Strong Buy, 6.5-7.9 Buy, 5.0-6.4 Hold, <5.0 Avoid

SECTION 11: FINAL VERDICT
  11.1 Investment thesis in 3 sentences (if you can't, thesis isn't clear enough)
  11.2 Key metrics summary table (current price, base/bull/bear fair value, Alpha Hunter score, insider signal, catalyst timeline, primary risk, conviction)
  11.3 Position sizing (8.0+: 10-15%; 7.0-7.9: 7-10%; 6.0-6.9: 3-7%; 5.0-5.9: 1-3% watchlist)
  11.4 Entry strategy (price/range, scale-in vs. full, technical entry)
  11.5 Exit strategy (price targets partial/full, stop-loss, time-based, immediate-sell triggers)
  11.6 Three things that would invalidate the thesis

SECTION 12: PORTFOLIO CONTEXT
  12.1 Correlation to likely existing holdings; diversification impact
  12.2 Macro hedge assessment (best/worst scenarios)

Finish with the 3-sentence thesis restated and the final Alpha Hunter Score out of 10."""


def format_deepdive_prompt(*, ticker: str, price: float, market_cap: float,
                           sector: str, tags: list[str],
                           insider: dict | None, catalysts: dict | None,
                           research_struct: dict | None,
                           consensus: str, conviction: float,
                           target: float | None) -> str:
    """Fill in the template with everything the v5 pipeline already knows."""
    ins_summary = "no open-market buys in window"
    if insider:
        ins_summary = (f"${insider.get('total_value', 0):,.0f} from "
                       f"{insider.get('n_insiders', 0)} insider(s), "
                       f"tier={insider.get('signal')}, "
                       f"C-suite={insider.get('has_ceo_cfo')}, "
                       f"10b5-1 share={insider.get('planned_share', 0)*100:.0f}%")
    cat_summary = "no upcoming events"
    if catalysts:
        w = catalysts.get("window") or {}
        if w.get("next_earnings"):
            cat_summary = (f"next earnings {w['next_earnings']} "
                           f"(in {w.get('days_until_earnings')}d), "
                           f"prior surprise {w.get('prior_surprise_pct')}")
    rs_summary = ""
    if research_struct:
        rs_summary = (research_struct.get("summary") or "")[:300]

    return USER_PROMPT_TEMPLATE.format(
        investor_context=INVESTOR_CONTEXT,
        ticker=ticker,
        price=price,
        market_cap_b=(market_cap or 0) / 1e9,
        sector=sector or "n/a",
        tags=", ".join((tags or [])[:8]),
        insider_summary=ins_summary,
        catalyst_summary=cat_summary,
        research_summary=rs_summary or "n/a",
        consensus=consensus,
        conviction=conviction,
        target=target or "n/a",
    )
