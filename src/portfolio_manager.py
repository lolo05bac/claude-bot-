"""
Portfolio Manager.

Takes swarm verdicts + current portfolio state and produces a set of
trade decisions (buy/sell/trim). Enforces all position sizing, sector
concentration, and risk limits.

This is the "PM" layer — the final risk gate before execution.
"""

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.config import Config
from src.ingestion import MarketData
from src.swarm import SwarmVerdict

log = logging.getLogger("pm")


@dataclass
class Position:
    ticker: str
    strategy: str
    shares: float
    entry_price: float
    current_price: float
    cost_basis: float  # shares * entry_price
    market_value: float  # shares * current_price
    unrealized_pnl: float
    unrealized_pnl_pct: float
    weight: float  # % of portfolio
    sector: str = ""
    days_held: int = 0
    stop_loss: float = 0.0
    take_profit: float = 0.0


@dataclass
class Portfolio:
    nav: float
    cash: float
    positions: Dict[str, Position] = field(default_factory=dict)
    daily_pnl: float = 0.0
    daily_pnl_pct: float = 0.0
    mtd_pnl_pct: float = 0.0
    ytd_pnl_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    sector_weights: Dict[str, float] = field(default_factory=dict)
    strategy_weights: Dict[str, float] = field(default_factory=dict)


@dataclass
class TradeOrder:
    ticker: str
    side: str  # "buy" | "sell" | "trim"
    strategy: str
    target_weight_pct: float
    notional_usd: float
    shares: int
    limit_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    rationale: str = ""
    swarm_score: float = 0.0
    disagreement: float = 0.0


@dataclass
class DailyDecisions:
    buys: List[TradeOrder] = field(default_factory=list)
    sells: List[TradeOrder] = field(default_factory=list)
    trims: List[TradeOrder] = field(default_factory=list)
    holds: List[str] = field(default_factory=list)  # tickers explicitly held
    rejected: List[tuple] = field(default_factory=list)  # (ticker, reason)
    notes: List[str] = field(default_factory=list)


class PortfolioManager:
    def __init__(self, config: Config):
        self.config = config

    def decide(
        self,
        verdicts: List[SwarmVerdict],
        portfolio: Portfolio,
        data: MarketData,
    ) -> DailyDecisions:
        """Main decision loop. Returns BUY/SELL/TRIM orders for the day."""
        decisions = DailyDecisions()

        # Step 1: Check circuit breakers FIRST
        if portfolio.daily_pnl_pct <= self.config.risk.daily_loss_circuit_breaker:
            decisions.notes.append(
                f"Circuit breaker tripped: daily P&L {portfolio.daily_pnl_pct:.2%} <= "
                f"{self.config.risk.daily_loss_circuit_breaker:.2%}. No new buys today."
            )
            log.warning(decisions.notes[-1])
            # Still allow exits (risk reduction) but no new buys
            decisions.sells.extend(self._check_exits(portfolio, verdicts, data))
            return decisions

        if portfolio.max_drawdown_pct <= self.config.risk.max_drawdown_halt:
            decisions.notes.append(
                f"Max drawdown halt: {portfolio.max_drawdown_pct:.2%}. Trading halted."
            )
            log.error(decisions.notes[-1])
            return decisions

        # Step 2: Evaluate existing positions (exits, trims)
        decisions.sells.extend(self._check_exits(portfolio, verdicts, data))
        decisions.trims.extend(self._check_trims(portfolio))

        # Step 3: Evaluate new buy candidates
        decisions.buys = self._select_buys(verdicts, portfolio, decisions.sells)

        # Step 4: Summarize explicit holds
        active_trades = {o.ticker for o in decisions.sells + decisions.trims + decisions.buys}
        decisions.holds = [t for t in portfolio.positions.keys() if t not in active_trades]

        return decisions

    # -------------------------------------------------------------------
    # Exit logic: stop-loss, take-profit, thesis break, time decay
    # -------------------------------------------------------------------
    def _check_exits(
        self,
        portfolio: Portfolio,
        verdicts: List[SwarmVerdict],
        data: MarketData,
    ) -> List[TradeOrder]:
        exits = []
        verdict_map = {v.ticker: v for v in verdicts}

        for ticker, pos in portfolio.positions.items():
            exit_reason = None

            # Stop-loss hit
            if pos.stop_loss and pos.current_price <= pos.stop_loss:
                exit_reason = f"Stop-loss hit at ${pos.current_price:.2f} (stop: ${pos.stop_loss:.2f})"

            # Take-profit hit
            elif pos.take_profit and pos.current_price >= pos.take_profit:
                exit_reason = f"Take-profit hit at ${pos.current_price:.2f} (target: ${pos.take_profit:.2f})"

            # Thesis break: swarm now says Strong Sell on something we own
            elif ticker in verdict_map and verdict_map[ticker].consensus == "Strong Sell":
                exit_reason = f"Swarm verdict flipped to Strong Sell: {verdict_map[ticker].synthesis}"

            # Time decay for swing trades past their horizon
            elif pos.strategy == "swing" and pos.days_held > 30:
                exit_reason = f"Swing trade time-out: held {pos.days_held} days"

            if exit_reason:
                exits.append(TradeOrder(
                    ticker=ticker,
                    side="sell",
                    strategy=pos.strategy,
                    target_weight_pct=0,
                    notional_usd=pos.market_value,
                    shares=int(pos.shares),
                    rationale=exit_reason,
                ))
                log.info(f"EXIT {ticker}: {exit_reason}")

        return exits

    # -------------------------------------------------------------------
    # Trim logic: positions that have run up past max size
    # -------------------------------------------------------------------
    def _check_trims(self, portfolio: Portfolio) -> List[TradeOrder]:
        trims = []
        max_pos = self.config.limits.max_single_position
        for ticker, pos in portfolio.positions.items():
            if pos.weight > max_pos + 0.02:  # 2% tolerance before trim
                target_notional = portfolio.nav * max_pos
                trim_notional = pos.market_value - target_notional
                trim_shares = int(trim_notional / pos.current_price)
                if trim_shares > 0:
                    trims.append(TradeOrder(
                        ticker=ticker,
                        side="trim",
                        strategy=pos.strategy,
                        target_weight_pct=max_pos * 100,
                        notional_usd=trim_notional,
                        shares=trim_shares,
                        rationale=f"Position {pos.weight:.1%} > max {max_pos:.0%} — trimming to target",
                    ))
                    log.info(f"TRIM {ticker}: {pos.weight:.1%} -> {max_pos:.0%}")
        return trims

    # -------------------------------------------------------------------
    # Buy logic: the core sizing decision
    # -------------------------------------------------------------------
    def _select_buys(
        self,
        verdicts: List[SwarmVerdict],
        portfolio: Portfolio,
        pending_sells: List[TradeOrder],
    ) -> List[TradeOrder]:
        buys = []

        # Filter to Buy / Strong Buy verdicts only
        buyable = [v for v in verdicts if v.consensus in ("Buy", "Strong Buy")]
        # Rank by consensus_score * (1 - disagreement) — reward conviction AND agreement
        buyable.sort(key=lambda v: v.consensus_score * (1 - v.disagreement_index), reverse=True)

        # Count positions per strategy
        strat_counts = {s: 0 for s in ["alpha_hunter", "swing", "quality", "event_driven"]}
        for pos in portfolio.positions.values():
            if pos.strategy in strat_counts:
                strat_counts[pos.strategy] += 1

        # Expected cash after pending sells
        cash_after_sells = portfolio.cash + sum(o.notional_usd for o in pending_sells)

        for v in buyable:
            # Skip if we already own it
            if v.ticker in portfolio.positions:
                continue

            # Check strategy slot availability
            max_for_strat = {
                "alpha_hunter": self.config.limits.max_alpha_positions,
                "swing": self.config.limits.max_swing_positions,
                "quality": self.config.limits.max_quality_positions,
                "event_driven": self.config.limits.max_event_positions,
            }.get(v.strategy, 3)

            if strat_counts.get(v.strategy, 0) >= max_for_strat:
                continue

            # Check sector concentration
            sector = self._get_sector(v.ticker)
            if sector and portfolio.sector_weights.get(sector, 0) >= self.config.limits.max_sector_exposure:
                continue

            # Size the position using Kelly-lite scaling
            target_pct = self._size_position(v)
            notional = portfolio.nav * target_pct

            # Don't deploy more than available cash (after sells)
            if notional > cash_after_sells:
                notional = cash_after_sells * 0.95  # leave a small buffer

            # Minimum viable position = 1% of NAV; skip if we can't hit that
            if notional < portfolio.nav * 0.01:
                continue

            # Respect min cash reserve
            min_cash = portfolio.nav * self.config.allocation.cash_reserve
            if (cash_after_sells - notional) < min_cash:
                continue

            # Price & share count
            price = v.weighted_target * 0.95 if v.weighted_target else None  # limit at ~95% of target
            current_price = self._get_current_price(v.ticker)
            shares = int(notional / current_price) if current_price else 0
            if shares <= 0:
                continue

            # Build the order
            order = TradeOrder(
                ticker=v.ticker,
                side="buy",
                strategy=v.strategy,
                target_weight_pct=target_pct * 100,
                notional_usd=shares * current_price,
                shares=shares,
                limit_price=current_price * 1.01,  # allow 1% slippage
                stop_loss=current_price * self._stop_loss_pct(v.strategy),
                take_profit=v.weighted_target,
                rationale=v.synthesis,
                swarm_score=v.consensus_score,
                disagreement=v.disagreement_index,
            )
            buys.append(order)

            # Update running totals
            cash_after_sells -= order.notional_usd
            strat_counts[v.strategy] += 1
            log.info(f"BUY {v.ticker}: ${order.notional_usd:,.0f} ({target_pct:.1%}) — {v.synthesis[:80]}")

        return buys

    def _size_position(self, v: SwarmVerdict) -> float:
        """
        Position sizing by strategy + conviction.

        Base sizes from config.allocation, scaled by conviction:
          - Max size at conviction 9+
          - Half size at conviction 7
          - Skip at conviction < 7 (already filtered out above)
        """
        strategy_max = {
            "alpha_hunter": 0.10,  # up to 10% per name
            "quality": 0.10,
            "swing": 0.04,
            "event_driven": 0.05,
        }.get(v.strategy, 0.03)

        # Conviction scaling: 7 -> 0.5x, 8 -> 0.75x, 9+ -> 1.0x
        if v.consensus_score >= 9: scale = 1.0
        elif v.consensus_score >= 8: scale = 0.75
        elif v.consensus_score >= 7: scale = 0.5
        else: scale = 0.33

        # Disagreement penalty: high disagreement = smaller size
        disagreement_penalty = 1.0 - (v.disagreement_index * 0.3)

        return strategy_max * scale * disagreement_penalty

    def _stop_loss_pct(self, strategy: str) -> float:
        """Stop-loss multiplier as fraction of entry price."""
        return {
            "alpha_hunter": 0.85,  # 15% stop
            "quality": 0.80,       # 20% stop (wider for LT holds)
            "swing": 0.92,         # 8% stop (tight)
            "event_driven": 0.88,  # 12% stop
        }.get(strategy, 0.90)

    def _get_sector(self, ticker: str) -> str:
        # In production: look up via sector map from ingestion layer
        return ""

    def _get_current_price(self, ticker: str) -> float:
        # In production: look up from latest ticker snapshot
        # For this stub, return a placeholder
        return 100.0
