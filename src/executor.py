"""
Broker execution layer.

Wraps the Alpaca API for both paper trading and live trading. Handles:
  - Submitting buy/sell/trim orders
  - Managing stop-loss and take-profit brackets
  - Fetching current portfolio state
  - Recording fills and transaction log
  - Kill switch for emergencies

Paper mode is the default. Live trading requires auto_approve=True in config
AND a daily approval check (which can be wired to Telegram/email in production).
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from src.config import Config
from src.portfolio_manager import DailyDecisions, Portfolio, Position, TradeOrder

log = logging.getLogger("executor")


@dataclass
class Fill:
    ticker: str
    side: str
    shares: int
    price: float
    notional: float
    filled_at: datetime
    order_id: str
    strategy: str
    rationale: str


class BrokerExecutor:
    def __init__(self, config: Config):
        self.config = config
        self._client = None

    @property
    def client(self):
        """Lazy-init Alpaca client so we don't fail when keys aren't set."""
        if self._client is None and self.config.api.alpaca_key:
            # In production:
            # from alpaca.trading.client import TradingClient
            # self._client = TradingClient(
            #     api_key=self.config.api.alpaca_key,
            #     secret_key=self.config.api.alpaca_secret,
            #     paper=self.config.paper_trading,
            # )
            pass
        return self._client

    async def get_portfolio(self) -> Portfolio:
        """Pull current portfolio state from broker."""
        if self.client is None:
            # Stub portfolio for dry-run / demo
            return Portfolio(nav=self.config.starting_capital, cash=self.config.starting_capital)

        # In production:
        # account = self.client.get_account()
        # positions = self.client.get_all_positions()
        # ... build Portfolio object from broker state ...
        return Portfolio(nav=self.config.starting_capital, cash=self.config.starting_capital)

    async def submit_paper(self, decisions: DailyDecisions) -> List[Fill]:
        """Paper trading: simulate fills at limit prices."""
        fills = []
        now = datetime.now()

        for order in decisions.sells + decisions.trims + decisions.buys:
            # Paper fills at the limit price (assumed market-hours execution)
            fill_price = order.limit_price or self._get_quote(order.ticker)
            fills.append(Fill(
                ticker=order.ticker,
                side=order.side,
                shares=order.shares,
                price=fill_price,
                notional=order.shares * fill_price,
                filled_at=now,
                order_id=f"paper-{now.timestamp():.0f}-{order.ticker}",
                strategy=order.strategy,
                rationale=order.rationale,
            ))
            log.info(f"PAPER FILL: {order.side.upper()} {order.shares} {order.ticker} @ ${fill_price:.2f}")

        self._record_fills(fills)
        return fills

    async def submit_live(self, decisions: DailyDecisions) -> List[Fill]:
        """Live trading: submit real orders. Requires approval gate upstream."""
        if not self.client:
            log.error("Cannot submit live orders — Alpaca client not initialized")
            return []

        fills = []
        for order in decisions.sells + decisions.trims + decisions.buys:
            try:
                # In production:
                # from alpaca.trading.requests import LimitOrderRequest
                # from alpaca.trading.enums import OrderSide, TimeInForce
                # req = LimitOrderRequest(
                #     symbol=order.ticker,
                #     qty=order.shares,
                #     side=OrderSide.BUY if order.side == "buy" else OrderSide.SELL,
                #     time_in_force=TimeInForce.DAY,
                #     limit_price=order.limit_price,
                # )
                # submitted = self.client.submit_order(req)
                # fill = Fill(..., order_id=submitted.id, ...)

                # Bracket order for buys: attach stop-loss + take-profit
                # if order.side == "buy" and order.stop_loss and order.take_profit:
                #     req.order_class = OrderClass.BRACKET
                #     req.stop_loss = StopLossRequest(stop_price=order.stop_loss)
                #     req.take_profit = TakeProfitRequest(limit_price=order.take_profit)

                log.info(f"LIVE ORDER: {order.side.upper()} {order.shares} {order.ticker}")
            except Exception as e:
                log.error(f"Order failed for {order.ticker}: {e}")

        self._record_fills(fills)
        return fills

    def kill_switch(self, reason: str):
        """Emergency: cancel all open orders and halt new trading."""
        log.critical(f"KILL SWITCH ENGAGED: {reason}")
        if self.client:
            # self.client.cancel_orders()
            pass
        # Write kill-switch flag file
        with open("data/KILL_SWITCH", "w") as f:
            f.write(f"{datetime.now().isoformat()} | {reason}\n")

    def _get_quote(self, ticker: str) -> float:
        """Fetch latest quote for paper fill pricing."""
        # In production: query Alpaca market data or last ingestion snapshot
        return 100.0

    def _record_fills(self, fills: List[Fill]):
        """Append fills to the trade log."""
        import csv
        from pathlib import Path
        log_file = Path("data/trade_log.csv")
        new_file = not log_file.exists()
        with open(log_file, "a", newline="") as f:
            writer = csv.writer(f)
            if new_file:
                writer.writerow([
                    "filled_at", "ticker", "side", "shares", "price",
                    "notional", "strategy", "order_id", "rationale",
                ])
            for fill in fills:
                writer.writerow([
                    fill.filled_at.isoformat(), fill.ticker, fill.side,
                    fill.shares, f"{fill.price:.4f}", f"{fill.notional:.2f}",
                    fill.strategy, fill.order_id, fill.rationale,
                ])
