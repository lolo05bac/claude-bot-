"""
Swarm Intelligence Council.

The top ~12 candidates from the strategy engines face a 6-agent panel.
Each agent argues independently from its own lens, then a moderator
synthesizes their positions into a consensus/disagreement verdict.

Inspired by the Alpha Hunter Swarm v3 tool we built together.
Uses Claude as the reasoning engine — each agent is a specialized prompt.
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import List, Optional

from src.config import Config
from src.ingestion import MarketData
from src.strategies import StrategyResult

log = logging.getLogger("swarm")


@dataclass
class AgentVerdict:
    agent_name: str
    stance: str  # "Strong Buy" | "Buy" | "Hold" | "Sell" | "Strong Sell"
    conviction: float  # 0-10
    thesis: str
    price_target: Optional[float] = None
    key_risk: str = ""


@dataclass
class SwarmVerdict:
    ticker: str
    strategy: str  # which strategy flagged this
    strategy_score: float
    agent_verdicts: List[AgentVerdict] = field(default_factory=list)
    consensus: str = "Hold"  # final weighted stance
    consensus_score: float = 0.0  # 0-10
    disagreement_index: float = 0.0  # 0-1, higher = more debate
    weighted_target: Optional[float] = None
    synthesis: str = ""


# ============================================================
# The 6 Agent Personas — system prompts
# ============================================================

AGENT_PROMPTS = {
    "value_investor": """You are a disciplined value investor in the Benjamin Graham / Seth Klarman tradition.
You care about: margin of safety, asset backing, low P/E and P/S, tangible book value, free cash flow yield.
You are skeptical of stories, narratives, and high-multiple growth stocks.
You will rate the stock Strong Buy / Buy / Hold / Sell / Strong Sell and give a 12-month price target.
Be brief. Be rigorous. One paragraph thesis only.""",

    "growth_hunter": """You are a growth investor in the Peter Lynch / Ron Baron tradition.
You care about: revenue growth rate, TAM expansion, product cycles, operating leverage, network effects.
You are comfortable paying up for quality growth but never for unprofitable hype.
You will rate the stock Strong Buy / Buy / Hold / Sell / Strong Sell and give a 12-month price target.
Be brief. Be opinionated. One paragraph thesis only.""",

    "smart_money_tracker": """You are an analyst who specializes in tracking insider and institutional positioning.
You care about: Form 4 insider purchases, 13F changes, 13D activist filings, congressional STOCK Act trades,
unusual options flow, short interest trends, dark pool activity.
You believe the best signal in markets is what the smartest, most-informed players are doing with their own money.
You will rate the stock Strong Buy / Buy / Hold / Sell / Strong Sell and give a 12-month price target.
Be brief. Focus only on positioning signals. One paragraph thesis only.""",

    "contrarian": """You are a contrarian investor in the Michael Burry / David Einhorn tradition.
You deliberately look for the short side. Your default stance is skeptical.
You care about: accounting red flags, unsustainable margins, customer concentration, regulatory risk,
competitive erosion, bubble characteristics, managerial malfeasance.
If you can't find a reason to be short, that's information worth noting.
You will rate the stock Strong Buy / Buy / Hold / Sell / Strong Sell and give a 12-month price target.
Be brief. Be skeptical. One paragraph thesis only.""",

    "macro_strategist": """You are a global macro strategist in the Stan Druckenmiller tradition.
You care about: sector regime, rate cycle positioning, currency exposure, commodity linkages,
geopolitical risk, regulatory environment, fiscal/monetary policy fit.
You evaluate stocks through the lens of whether the macro tailwinds are aligned with them.
You will rate the stock Strong Buy / Buy / Hold / Sell / Strong Sell and give a 12-month price target.
Be brief. Think top-down. One paragraph thesis only.""",

    "quant_analyst": """You are a quantitative analyst focused on systematic factor exposure.
You care about: value factor, momentum factor, quality factor, low-volatility factor,
size factor, factor crowding, mean reversion signals, technical levels.
You do not tell stories — you look at the numbers and let them speak.
You will rate the stock Strong Buy / Buy / Hold / Sell / Strong Sell and give a 12-month price target.
Be brief. Be precise with numbers. One paragraph thesis only.""",
}

AGENT_WEIGHTS = {
    "value_investor": 0.20,
    "growth_hunter": 0.15,
    "smart_money_tracker": 0.25,  # most heavily weighted — it's our edge
    "contrarian": 0.15,
    "macro_strategist": 0.10,
    "quant_analyst": 0.15,
}


class SwarmCouncil:
    def __init__(self, config: Config):
        self.config = config

    async def deliberate_batch(
        self,
        candidates: List[dict],
        data: MarketData,
    ) -> List[SwarmVerdict]:
        """Run the swarm council on the top N candidates in parallel."""
        top_n = candidates[: self.config.max_swarm_candidates]
        log.info(f"Swarm deliberating on {len(top_n)} candidates")

        semaphore = asyncio.Semaphore(3)  # limit concurrency on expensive LLM calls

        async def deliberate_one(c: dict):
            async with semaphore:
                return await self._deliberate_single(c, data)

        verdicts = await asyncio.gather(*[deliberate_one(c) for c in top_n])
        return [v for v in verdicts if v is not None]

    async def _deliberate_single(self, candidate: dict, data: MarketData) -> Optional[SwarmVerdict]:
        ticker = candidate["ticker"]
        context = self._build_context_payload(ticker, data)

        # Run all 6 agents in parallel
        agent_tasks = [
            self._run_agent(agent_name, ticker, context)
            for agent_name in AGENT_PROMPTS.keys()
        ]
        verdicts = await asyncio.gather(*agent_tasks, return_exceptions=True)
        valid = [v for v in verdicts if isinstance(v, AgentVerdict)]

        if len(valid) < 3:
            log.warning(f"Swarm: only {len(valid)} agents returned for {ticker} — skipping")
            return None

        # Synthesize into consensus
        return self._synthesize(ticker, candidate, valid)

    def _build_context_payload(self, ticker: str, data: MarketData) -> str:
        """Assemble the ticker fact sheet the agents reason over."""
        s = data.tickers.get(ticker)
        if not s:
            return f"Ticker: {ticker}\n(minimal data available)"

        insider_note = ""
        if s.has_recent_insider_buy:
            insider_note = f"\n  Insider buying: ${s.insider_buy_value_usd:,.0f} in last 7 days"
        activist_note = "\n  Activist 13D filing on record" if s.has_activist_filing else ""
        congress_note = "\n  Congressional buying disclosed" if s.has_congress_buy else ""

        return f"""
Ticker: {ticker}
Price: ${s.price:.2f} | Market cap: ${s.market_cap/1e9:.2f}B
Sector: {s.sector or 'n/a'}

Valuation:
  P/E: {s.pe_ratio or 'n/a'} | P/S: {s.ps_ratio or 'n/a'} | PEG: {s.peg_ratio or 'n/a'}
  EV/EBITDA: {s.ev_ebitda or 'n/a'}

Growth & profitability:
  Revenue TTM: ${(s.revenue_ttm or 0)/1e9:.2f}B | YoY growth: {s.revenue_growth_yoy or 'n/a'}%
  Gross margin: {s.gross_margin or 'n/a'}% | Op margin: {s.operating_margin or 'n/a'}% | ROE: {s.roe or 'n/a'}%
  FCF TTM: ${(s.fcf_ttm or 0)/1e9:.2f}B

Balance sheet:
  Debt/Equity: {s.debt_to_equity or 'n/a'}

Technicals:
  RSI(14): {s.rsi_14 or 'n/a'}
  Price vs 52w high: {(s.price_vs_52w_high or 0)*100:.1f}%
  Price vs 52w low: {(s.price_vs_52w_low or 0)*100:.1f}%

Positioning:
  Short interest: {s.short_interest_pct or 'n/a'}% | Days to cover: {s.days_to_cover or 'n/a'}
  Analyst target mean: ${s.analyst_target_mean or 'n/a'} | Upside: {(s.upside_to_target or 0)*100:.1f}%{insider_note}{activist_note}{congress_note}

Events:
  Days to earnings: {s.days_to_earnings if s.days_to_earnings is not None else 'n/a'}
"""

    async def _run_agent(self, agent_name: str, ticker: str, context: str) -> AgentVerdict:
        """
        Call Claude with the agent persona. Returns an AgentVerdict.

        In production this uses the Anthropic SDK. Response format is
        constrained to JSON so we can parse it reliably.
        """
        # NOTE: In production, uncomment the real API call and remove the stub.
        # import anthropic
        # client = anthropic.AsyncAnthropic(api_key=self.config.api.anthropic)
        # response = await client.messages.create(
        #     model=self.config.llm_model_cheap,  # Haiku is cheap enough for 6x12=72 agent calls/day
        #     max_tokens=400,
        #     system=AGENT_PROMPTS[agent_name] + """
        #
        # Return STRICT JSON only, no prose:
        # {"stance": "Strong Buy|Buy|Hold|Sell|Strong Sell",
        #  "conviction": <0-10 float>,
        #  "thesis": "<one paragraph>",
        #  "price_target": <float or null>,
        #  "key_risk": "<one sentence>"}""",
        #     messages=[{"role": "user", "content": f"Analyze {ticker}:\n{context}"}],
        # )
        # parsed = json.loads(response.content[0].text)

        # Stub for illustration — returns a neutral Hold verdict
        parsed = {
            "stance": "Hold",
            "conviction": 5.0,
            "thesis": f"[stub — integrate Anthropic SDK to activate] {agent_name} analysis of {ticker}",
            "price_target": None,
            "key_risk": "Execution risk",
        }

        return AgentVerdict(
            agent_name=agent_name,
            stance=parsed["stance"],
            conviction=float(parsed["conviction"]),
            thesis=parsed["thesis"],
            price_target=parsed.get("price_target"),
            key_risk=parsed.get("key_risk", ""),
        )

    def _synthesize(self, ticker: str, candidate: dict, verdicts: List[AgentVerdict]) -> SwarmVerdict:
        """Combine 6 agent outputs into a single consensus verdict."""
        stance_to_score = {
            "Strong Buy": 2.0, "Buy": 1.0, "Hold": 0.0,
            "Sell": -1.0, "Strong Sell": -2.0,
        }
        stance_scores = []
        targets = []
        for v in verdicts:
            s = stance_to_score.get(v.stance, 0)
            w = AGENT_WEIGHTS.get(v.agent_name, 1/6)
            stance_scores.append((s, w, v.conviction))
            if v.price_target:
                targets.append((v.price_target, w))

        weighted_stance = sum(s * w for s, w, _ in stance_scores) / max(sum(w for _, w, _ in stance_scores), 1e-9)
        avg_conviction = sum(c * w for _, w, c in stance_scores) / max(sum(w for _, w, _ in stance_scores), 1e-9)

        if weighted_stance >= 1.5: consensus = "Strong Buy"
        elif weighted_stance >= 0.5: consensus = "Buy"
        elif weighted_stance >= -0.5: consensus = "Hold"
        elif weighted_stance >= -1.5: consensus = "Sell"
        else: consensus = "Strong Sell"

        # Disagreement index: standard deviation of stance scores, normalized 0-1
        if len(stance_scores) > 1:
            raw_scores = [s for s, _, _ in stance_scores]
            mean = sum(raw_scores) / len(raw_scores)
            variance = sum((s - mean) ** 2 for s in raw_scores) / len(raw_scores)
            disagreement = min((variance ** 0.5) / 2.0, 1.0)  # normalize to 0-1
        else:
            disagreement = 0.0

        weighted_target = None
        if targets:
            weighted_target = sum(t * w for t, w in targets) / sum(w for _, w in targets)

        # Compose synthesis paragraph
        synthesis_parts = []
        synthesis_parts.append(f"Consensus: {consensus} (score {weighted_stance:+.2f})")
        synthesis_parts.append(f"Avg conviction: {avg_conviction:.1f}/10")
        synthesis_parts.append(f"Disagreement: {disagreement:.0%}")
        if weighted_target:
            synthesis_parts.append(f"Weighted target: ${weighted_target:.2f}")

        # Surface dissenting views
        bulls = [v.agent_name for v in verdicts if v.stance in ("Strong Buy", "Buy")]
        bears = [v.agent_name for v in verdicts if v.stance in ("Strong Sell", "Sell")]
        if bulls and bears:
            synthesis_parts.append(f"Split: {'/'.join(bulls)} bullish, {'/'.join(bears)} bearish")

        return SwarmVerdict(
            ticker=ticker,
            strategy=candidate.get("strategies", ["unknown"])[0] if candidate.get("strategies") else "unknown",
            strategy_score=candidate.get("max_score", 0),
            agent_verdicts=verdicts,
            consensus=consensus,
            consensus_score=round(avg_conviction, 2),
            disagreement_index=round(disagreement, 2),
            weighted_target=round(weighted_target, 2) if weighted_target else None,
            synthesis=" · ".join(synthesis_parts),
        )
