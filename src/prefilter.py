"""
Quant pre-filter.

Narrows the 3000-ticker universe down to ~400 candidates worth deep analysis.
Pure mechanical screens — no LLM, no judgment. Just math.

Runs in ~30 seconds. Keeps the LLM spend reasonable downstream.
"""

import logging
from dataclasses import dataclass
from typing import List, Set

from src.config import Config
from src.ingestion import MarketData, TickerSnapshot

log = logging.getLogger("prefilter")


@dataclass
class Candidate:
    """A ticker that passed at least one pre-filter screen."""
    ticker: str
    snapshot: TickerSnapshot
    triggered_screens: List[str]


class QuantPreFilter:
    """
    Applies a battery of mechanical screens. A ticker only needs to pass
    ONE screen to move to the next stage — the strategy engines will
    figure out which one it fits best.
    """

    def __init__(self, config: Config):
        self.config = config

    def screen(self, data: MarketData) -> List[Candidate]:
        """Run all screens, return unique candidates."""
        all_candidates = {}

        screens = [
            ("liquidity_floor", self._screen_liquidity),
            ("insider_buy_cluster", self._screen_insider_buy),
            ("activist_stake", self._screen_activist),
            ("congress_buy", self._screen_congress),
            ("deep_value", self._screen_deep_value),
            ("oversold_quality", self._screen_oversold_quality),
            ("short_squeeze", self._screen_short_squeeze),
            ("earnings_in_14d", self._screen_earnings_soon),
            ("52w_low_bounce", self._screen_52w_low_bounce),
            ("52w_high_breakout", self._screen_52w_high_breakout),
            ("rsi_extreme", self._screen_rsi_extreme),
            ("peg_under_one", self._screen_peg_under_one),
            ("high_fcf_yield", self._screen_high_fcf_yield),
            ("revenue_acceleration", self._screen_revenue_acceleration),
        ]

        # Apply universe filters first (liquidity, price minimums)
        universe = self._apply_universe_filter(data)
        log.info(f"Post-universe filter: {len(universe)} tickers")

        for screen_name, screen_fn in screens:
            passed = screen_fn(universe)
            if screen_name != "liquidity_floor":  # liquidity is just the baseline
                log.info(f"  Screen '{screen_name}': {len(passed)} tickers")
                for ticker in passed:
                    if ticker not in all_candidates:
                        all_candidates[ticker] = Candidate(
                            ticker=ticker,
                            snapshot=universe[ticker],
                            triggered_screens=[],
                        )
                    all_candidates[ticker].triggered_screens.append(screen_name)

        return list(all_candidates.values())

    def _apply_universe_filter(self, data: MarketData) -> dict:
        """Apply baseline filters: price, volume, market cap."""
        cfg = self.config
        filtered = {}
        for ticker, snap in data.tickers.items():
            if snap.price < cfg.min_price:
                continue
            if snap.avg_volume_20d and snap.avg_volume_20d < cfg.min_avg_volume:
                continue
            if snap.market_cap and snap.market_cap < cfg.min_market_cap:
                continue
            filtered[ticker] = snap
        return filtered

    # ---- Individual screens ----

    def _screen_liquidity(self, universe: dict) -> Set[str]:
        return set(universe.keys())

    def _screen_insider_buy(self, universe: dict) -> Set[str]:
        """Tickers with insider purchase >= $100K in last 7 days."""
        return {t for t, s in universe.items()
                if s.has_recent_insider_buy and s.insider_buy_value_usd >= 100_000}

    def _screen_activist(self, universe: dict) -> Set[str]:
        """Tickers with 13D activist filing."""
        return {t for t, s in universe.items() if s.has_activist_filing}

    def _screen_congress(self, universe: dict) -> Set[str]:
        """Tickers purchased by members of Congress recently."""
        return {t for t, s in universe.items() if s.has_congress_buy}

    def _screen_deep_value(self, universe: dict) -> Set[str]:
        """Low P/E, low P/S, positive FCF."""
        return {t for t, s in universe.items()
                if s.pe_ratio is not None and 0 < s.pe_ratio < 12
                and s.ps_ratio is not None and 0 < s.ps_ratio < 2
                and s.fcf_ttm is not None and s.fcf_ttm > 0}

    def _screen_oversold_quality(self, universe: dict) -> Set[str]:
        """ROE > 15%, down > 30% from 52w high, positive FCF."""
        return {t for t, s in universe.items()
                if s.roe is not None and s.roe > 15
                and s.price_vs_52w_high is not None and s.price_vs_52w_high < -0.30
                and s.fcf_ttm is not None and s.fcf_ttm > 0}

    def _screen_short_squeeze(self, universe: dict) -> Set[str]:
        """Short interest > 15% + days to cover > 3."""
        return {t for t, s in universe.items()
                if s.short_interest_pct is not None and s.short_interest_pct > 15
                and s.days_to_cover is not None and s.days_to_cover > 3}

    def _screen_earnings_soon(self, universe: dict) -> Set[str]:
        """Earnings in next 14 days."""
        return {t for t, s in universe.items()
                if s.days_to_earnings is not None and 0 <= s.days_to_earnings <= 14}

    def _screen_52w_low_bounce(self, universe: dict) -> Set[str]:
        """Within 10% of 52-week low — potential mean reversion."""
        return {t for t, s in universe.items()
                if s.price_vs_52w_low is not None and 0 <= s.price_vs_52w_low < 0.10}

    def _screen_52w_high_breakout(self, universe: dict) -> Set[str]:
        """Within 3% of 52-week high — potential breakout."""
        return {t for t, s in universe.items()
                if s.price_vs_52w_high is not None and -0.03 <= s.price_vs_52w_high <= 0}

    def _screen_rsi_extreme(self, universe: dict) -> Set[str]:
        """RSI < 30 (oversold) or > 70 (overbought)."""
        return {t for t, s in universe.items()
                if s.rsi_14 is not None and (s.rsi_14 < 30 or s.rsi_14 > 70)}

    def _screen_peg_under_one(self, universe: dict) -> Set[str]:
        """PEG ratio < 1.0 — growth at reasonable price."""
        return {t for t, s in universe.items()
                if s.peg_ratio is not None and 0 < s.peg_ratio < 1.0}

    def _screen_high_fcf_yield(self, universe: dict) -> Set[str]:
        """FCF yield > 8% — cheap on cash flow basis."""
        return {t for t, s in universe.items()
                if s.fcf_ttm is not None and s.market_cap and s.market_cap > 0
                and (s.fcf_ttm / s.market_cap) > 0.08}

    def _screen_revenue_acceleration(self, universe: dict) -> Set[str]:
        """Revenue growth > 25% YoY."""
        return {t for t, s in universe.items()
                if s.revenue_growth_yoy is not None and s.revenue_growth_yoy > 25}
