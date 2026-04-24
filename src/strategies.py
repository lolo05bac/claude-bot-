"""
The four strategy engines.

Each engine takes the pre-filtered candidates and scores them on its own
criteria. Output is a ranked list of StrategyResult objects that flow to
the swarm council.

All four engines inherit from BaseStrategyEngine which handles the common
async batch scoring pattern.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional

from src.config import Config
from src.ingestion import MarketData, TickerSnapshot
from src.prefilter import Candidate

log = logging.getLogger("strategies")


@dataclass
class StrategyResult:
    ticker: str
    strategy: str
    score: float  # 0-10
    thesis: str
    entry_price: float
    target_price: float
    stop_loss: float
    time_horizon_days: int
    confidence: float  # 0-1
    key_catalysts: List[str] = field(default_factory=list)
    risks: List[str] = field(default_factory=list)
    sub_scores: dict = field(default_factory=dict)


class BaseStrategyEngine(ABC):
    name: str = "base"
    min_score_to_pass: float = 6.0

    def __init__(self, config: Config):
        self.config = config

    async def score_batch(self, candidates: List[Candidate], data: MarketData) -> List[StrategyResult]:
        """Score all candidates, return those above min_score, sorted desc."""
        semaphore = asyncio.Semaphore(20)

        async def score_one(c: Candidate) -> Optional[StrategyResult]:
            async with semaphore:
                try:
                    return await self.score(c, data)
                except Exception as e:
                    log.debug(f"[{self.name}] Failed to score {c.ticker}: {e}")
                    return None

        results = await asyncio.gather(*[score_one(c) for c in candidates])
        filtered = [r for r in results if r is not None and r.score >= self.min_score_to_pass]
        filtered.sort(key=lambda r: r.score, reverse=True)
        log.info(f"[{self.name}] {len(filtered)} candidates passed (score >= {self.min_score_to_pass})")
        return filtered

    @abstractmethod
    async def score(self, candidate: Candidate, data: MarketData) -> Optional[StrategyResult]:
        ...


# ============================================================
# ENGINE 1: ALPHA HUNTER — undervalued + insider + catalyst
# ============================================================

class AlphaHunterEngine(BaseStrategyEngine):
    """
    The flagship strategy. Implements the 8-dimension Alpha Hunter scorecard
    that we developed together across this conversation.

    Weights (from config):
      Valuation gap     20%
      Catalyst clarity  20%
      Revenue growth    15%
      Insider signal    15%
      Balance sheet     10%
      Moat              10%
      Management         5%
      Macro              5%

    Looks for KLAR/FOUR/CPNG-style setups: cheap valuation + insider buying
    + clear catalyst within 12-18 months.
    """
    name = "alpha_hunter"

    def __init__(self, config: Config):
        super().__init__(config)
        self.min_score_to_pass = config.min_alpha_hunter_score
        self.weights = config.scoring_weights

    async def score(self, candidate: Candidate, data: MarketData) -> Optional[StrategyResult]:
        s = candidate.snapshot
        sub = {}

        # Valuation gap — how mispriced is this vs intrinsic + vs peers?
        sub["valuation_gap"] = self._score_valuation_gap(s)

        # Catalyst clarity — is there a near-term event that forces re-rating?
        sub["catalyst_clarity"] = self._score_catalyst(s, candidate, data)

        # Revenue growth
        sub["revenue_growth"] = self._score_growth(s)

        # Insider signal — THE core alpha hunter signal
        sub["insider_signal"] = self._score_insider(s, data)

        # Balance sheet
        sub["balance_sheet"] = self._score_balance_sheet(s)

        # Moat — hard to quantify, use margin stability + ROE as proxy
        sub["moat"] = self._score_moat(s)

        # Management — proxy using capital allocation track record
        sub["management"] = 6.0  # default — upgraded in swarm council

        # Macro — sector fit + current regime
        sub["macro"] = self._score_macro(s, data)

        # Weighted composite
        composite = sum(sub[k] * self.weights[k] for k in sub)

        # Only produce results above threshold
        if composite < self.min_score_to_pass:
            return None

        # Build thesis + trade parameters
        target = self._estimate_target(s, composite)
        stop = s.price * 0.88 if s.price else 0  # -12% default stop for 12+ month holds

        catalysts = []
        risks = []
        if s.has_recent_insider_buy:
            catalysts.append(f"Insider purchase of ${s.insider_buy_value_usd:,.0f}")
        if s.has_activist_filing:
            catalysts.append("Recent activist 13D filing")
        if s.has_congress_buy:
            catalysts.append("Congressional buying activity")
        if s.days_to_earnings is not None and s.days_to_earnings <= 14:
            catalysts.append(f"Earnings in {s.days_to_earnings} days")
        if s.upside_to_target and s.upside_to_target > 0.30:
            catalysts.append(f"{s.upside_to_target*100:.0f}% upside to analyst PT")

        if s.debt_to_equity and s.debt_to_equity > 1.5:
            risks.append("Elevated leverage")
        if s.revenue_growth_yoy is not None and s.revenue_growth_yoy < 5:
            risks.append("Revenue deceleration")

        return StrategyResult(
            ticker=candidate.ticker,
            strategy="alpha_hunter",
            score=round(composite, 2),
            thesis=self._build_thesis(candidate.ticker, s, sub),
            entry_price=s.price,
            target_price=target,
            stop_loss=stop,
            time_horizon_days=270,  # ~9 months
            confidence=min(composite / 10, 0.95),
            key_catalysts=catalysts,
            risks=risks,
            sub_scores=sub,
        )

    def _score_valuation_gap(self, s: TickerSnapshot) -> float:
        score = 5.0
        # PEG ratio is the cleanest single measure
        if s.peg_ratio is not None:
            if s.peg_ratio < 0.5: score += 3.0
            elif s.peg_ratio < 1.0: score += 2.0
            elif s.peg_ratio < 1.5: score += 1.0
            elif s.peg_ratio > 3.0: score -= 2.0
        # P/S < 2 is cheap for most sectors
        if s.ps_ratio is not None and 0 < s.ps_ratio < 2: score += 1.0
        # FCF yield > 8% is strong
        if s.fcf_ttm and s.market_cap:
            fcf_yield = s.fcf_ttm / s.market_cap
            if fcf_yield > 0.10: score += 1.0
            elif fcf_yield > 0.05: score += 0.5
        return min(max(score, 0), 10)

    def _score_catalyst(self, s: TickerSnapshot, c: Candidate, data: MarketData) -> float:
        score = 4.0
        if s.days_to_earnings is not None and 0 <= s.days_to_earnings <= 14: score += 2.0
        if s.has_activist_filing: score += 2.5
        if s.has_recent_insider_buy: score += 1.5
        if s.has_congress_buy: score += 1.0
        if s.unusual_options_activity: score += 1.0
        return min(max(score, 0), 10)

    def _score_growth(self, s: TickerSnapshot) -> float:
        if s.revenue_growth_yoy is None: return 5.0
        if s.revenue_growth_yoy > 50: return 10.0
        if s.revenue_growth_yoy > 30: return 9.0
        if s.revenue_growth_yoy > 20: return 8.0
        if s.revenue_growth_yoy > 10: return 7.0
        if s.revenue_growth_yoy > 5: return 6.0
        if s.revenue_growth_yoy > 0: return 5.0
        return 3.0

    def _score_insider(self, s: TickerSnapshot, data: MarketData) -> float:
        if not s.has_recent_insider_buy: return 4.0
        v = s.insider_buy_value_usd
        # Scale: $100M+ = 10, $10M+ = 9, $1M+ = 8, $100K+ = 6
        if v >= 100_000_000: return 10.0
        if v >= 10_000_000: return 9.0
        if v >= 1_000_000: return 8.0
        if v >= 100_000: return 6.0
        return 4.0

    def _score_balance_sheet(self, s: TickerSnapshot) -> float:
        score = 6.0
        if s.debt_to_equity is not None:
            if s.debt_to_equity < 0.3: score += 2.0
            elif s.debt_to_equity < 0.5: score += 1.0
            elif s.debt_to_equity > 2.0: score -= 2.0
            elif s.debt_to_equity > 1.0: score -= 1.0
        if s.fcf_ttm is not None and s.fcf_ttm > 0: score += 1.0
        return min(max(score, 0), 10)

    def _score_moat(self, s: TickerSnapshot) -> float:
        score = 5.0
        if s.gross_margin is not None and s.gross_margin > 60: score += 2.0
        elif s.gross_margin is not None and s.gross_margin > 40: score += 1.0
        if s.operating_margin is not None and s.operating_margin > 20: score += 1.0
        if s.roe is not None and s.roe > 20: score += 1.0
        return min(max(score, 0), 10)

    def _score_macro(self, s: TickerSnapshot, data: MarketData) -> float:
        base = 5.0
        if data.macro.market_regime == "bull": base += 1.0
        elif data.macro.market_regime == "bear": base -= 1.0
        if data.macro.vix > 30: base -= 1.0  # high vol = de-risk
        return min(max(base, 0), 10)

    def _estimate_target(self, s: TickerSnapshot, composite: float) -> float:
        """Rough target price based on composite score and analyst PT."""
        if s.analyst_target_mean and s.analyst_target_mean > s.price:
            return s.analyst_target_mean
        # Fallback: score-implied upside
        multiplier = 1.0 + (composite - 5) * 0.15  # 8.5 score -> 1.525x
        return s.price * multiplier if s.price else 0

    def _build_thesis(self, ticker: str, s: TickerSnapshot, sub: dict) -> str:
        parts = []
        if sub.get("valuation_gap", 0) >= 7:
            parts.append("objectively cheap on multiple metrics")
        if sub.get("insider_signal", 0) >= 8:
            parts.append(f"strong insider buying signal (${s.insider_buy_value_usd:,.0f})")
        if sub.get("revenue_growth", 0) >= 8:
            parts.append(f"{s.revenue_growth_yoy:.0f}% revenue growth")
        if sub.get("catalyst_clarity", 0) >= 8:
            parts.append("clear near-term catalyst")
        return f"{ticker}: " + ", ".join(parts) if parts else f"{ticker}: composite alpha setup"


# ============================================================
# ENGINE 2: SWING TRADER — short-term technical setups
# ============================================================

class SwingEngine(BaseStrategyEngine):
    """
    Momentum, squeeze, and mean-reversion setups. 3-30 day holds.
    """
    name = "swing"

    def __init__(self, config: Config):
        super().__init__(config)
        self.min_score_to_pass = config.min_swing_score

    async def score(self, candidate: Candidate, data: MarketData) -> Optional[StrategyResult]:
        s = candidate.snapshot
        score = 5.0
        sub = {}
        catalysts = []

        # Short squeeze setup
        if s.short_interest_pct and s.short_interest_pct > 20:
            score += 2.0
            catalysts.append(f"{s.short_interest_pct:.1f}% short interest")
            sub["squeeze_potential"] = 9.0
        elif s.short_interest_pct and s.short_interest_pct > 15:
            score += 1.0
            sub["squeeze_potential"] = 7.0
        else:
            sub["squeeze_potential"] = 5.0

        # Oversold bounce (RSI < 30 on a stock above its 200DMA long-term)
        if s.rsi_14 is not None and s.rsi_14 < 30:
            score += 1.5
            catalysts.append(f"RSI {s.rsi_14:.0f} — oversold")
            sub["oversold_bounce"] = 8.0

        # Near 52-week low — mean reversion
        if s.price_vs_52w_low is not None and s.price_vs_52w_low < 0.05:
            score += 1.0
            catalysts.append("Within 5% of 52-week low")
            sub["mean_reversion"] = 7.5

        # Earnings catalyst
        if s.days_to_earnings is not None and 0 < s.days_to_earnings <= 7:
            score += 1.5
            catalysts.append(f"Earnings in {s.days_to_earnings} days")
            sub["earnings_catalyst"] = 8.0

        # Unusual options activity
        if s.unusual_options_activity:
            score += 1.0
            catalysts.append("Unusual options activity detected")
            sub["options_flow"] = 8.0

        # Activist catalyst (short-term pop potential)
        if s.has_activist_filing:
            score += 1.5
            catalysts.append("Activist 13D filed")

        if score < self.min_score_to_pass:
            return None

        # Tighter stops for swing trades
        stop = s.price * 0.92 if s.price else 0
        # Aim for 1.5-2x risk as reward
        target = s.price * 1.25 if s.price else 0

        return StrategyResult(
            ticker=candidate.ticker,
            strategy="swing",
            score=round(min(score, 10), 2),
            thesis=f"{candidate.ticker}: swing setup — {', '.join(catalysts[:2])}",
            entry_price=s.price,
            target_price=target,
            stop_loss=stop,
            time_horizon_days=21,
            confidence=min(score / 10, 0.8),
            key_catalysts=catalysts,
            sub_scores=sub,
        )


# ============================================================
# ENGINE 3: QUALITY COMPOUNDER — wide moat, fair price, multi-year hold
# ============================================================

class QualityEngine(BaseStrategyEngine):
    """
    MSFT, NOW, CPNG-style holdings. High ROE, wide moat, durable growth.
    Bought at fair-or-better prices for multi-year holds.
    """
    name = "quality"

    def __init__(self, config: Config):
        super().__init__(config)
        self.min_score_to_pass = config.min_quality_score

    async def score(self, candidate: Candidate, data: MarketData) -> Optional[StrategyResult]:
        s = candidate.snapshot
        score = 5.0
        sub = {}

        # ROE is the single best quality signal
        if s.roe is not None:
            if s.roe > 30: score += 2.5; sub["roe"] = 10
            elif s.roe > 20: score += 2.0; sub["roe"] = 9
            elif s.roe > 15: score += 1.0; sub["roe"] = 7
            elif s.roe < 5: score -= 1.0

        # Operating margin — moat proxy
        if s.operating_margin is not None:
            if s.operating_margin > 30: score += 1.5
            elif s.operating_margin > 20: score += 1.0

        # Gross margin stability — pricing power
        if s.gross_margin is not None and s.gross_margin > 50: score += 1.0

        # Revenue growth — need at least 10% to be a compounder
        if s.revenue_growth_yoy is not None:
            if s.revenue_growth_yoy > 20: score += 1.5
            elif s.revenue_growth_yoy > 15: score += 1.0
            elif s.revenue_growth_yoy > 10: score += 0.5
            elif s.revenue_growth_yoy < 5: score -= 1.0

        # FCF positive
        if s.fcf_ttm is not None and s.fcf_ttm > 0: score += 0.5

        # Not egregiously priced — we want "fair OR better"
        if s.peg_ratio is not None and s.peg_ratio > 2.5:
            score -= 1.0

        if score < self.min_score_to_pass:
            return None

        # Quality compounders get wider stops and long targets
        stop = s.price * 0.75 if s.price else 0
        target = s.price * 1.50 if s.price else 0  # 50% over multi-year hold

        return StrategyResult(
            ticker=candidate.ticker,
            strategy="quality",
            score=round(min(score, 10), 2),
            thesis=f"{candidate.ticker}: quality compounder — high ROE ({s.roe}), durable growth",
            entry_price=s.price,
            target_price=target,
            stop_loss=stop,
            time_horizon_days=730,  # 2 years
            confidence=min(score / 10, 0.9),
            key_catalysts=["Long-term compounding", "Wide moat"],
            sub_scores=sub,
        )


# ============================================================
# ENGINE 4: EVENT-DRIVEN — M&A arb, spinoffs, activist campaigns
# ============================================================

class EventDrivenEngine(BaseStrategyEngine):
    """
    M&A arbitrage (deal spreads), post-spinoff opportunities,
    activist campaigns, bankruptcy emergence, distressed turnarounds.
    """
    name = "event_driven"

    def __init__(self, config: Config):
        super().__init__(config)
        self.min_score_to_pass = config.min_event_driven_score

    async def score(self, candidate: Candidate, data: MarketData) -> Optional[StrategyResult]:
        s = candidate.snapshot
        score = 4.0
        catalysts = []

        # Activist 13D campaign is the strongest event signal
        if s.has_activist_filing:
            score += 3.5
            catalysts.append("Activist 13D campaign")

        # Heavy insider buying during a distressed period = turnaround signal
        if s.has_recent_insider_buy and s.insider_buy_value_usd > 5_000_000:
            if s.price_vs_52w_high and s.price_vs_52w_high < -0.40:
                score += 2.5
                catalysts.append(f"${s.insider_buy_value_usd:,.0f} insider buy during -{abs(s.price_vs_52w_high)*100:.0f}% drawdown")

        # Congressional buying — informational edge on policy events
        if s.has_congress_buy:
            score += 1.0
            catalysts.append("Congressional trade disclosure")

        # Deep drawdown + FCF positive = classic turnaround setup
        if (s.price_vs_52w_high is not None and s.price_vs_52w_high < -0.50
                and s.fcf_ttm is not None and s.fcf_ttm > 0):
            score += 1.5
            catalysts.append(f"Down {abs(s.price_vs_52w_high)*100:.0f}% from 52w high, still FCF positive")

        if score < self.min_score_to_pass:
            return None

        stop = s.price * 0.88 if s.price else 0
        target = s.price * 1.40 if s.price else 0

        return StrategyResult(
            ticker=candidate.ticker,
            strategy="event_driven",
            score=round(min(score, 10), 2),
            thesis=f"{candidate.ticker}: event-driven setup — {catalysts[0] if catalysts else 'misc'}",
            entry_price=s.price,
            target_price=target,
            stop_loss=stop,
            time_horizon_days=180,
            confidence=min(score / 10, 0.85),
            key_catalysts=catalysts,
        )
