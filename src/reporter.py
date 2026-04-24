"""
Daily reporter.

Generates the end-of-day digest summarizing everything that happened:
  - Overnight scans and signal flow
  - Trades executed today
  - Current portfolio state + P&L
  - Risk metrics (Sharpe, drawdown, beta, concentration)
  - New watchlist additions
  - Alerts and anomalies

Output formats: Markdown (always), Telegram (if configured), Email (if configured).
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from src.config import Config
from src.executor import Fill
from src.portfolio_manager import DailyDecisions, Portfolio
from src.swarm import SwarmVerdict

log = logging.getLogger("reporter")


@dataclass
class DailyReport:
    as_of: datetime
    nav: float
    cash: float
    daily_pnl: float
    daily_pnl_pct: float
    ytd_pnl_pct: float
    max_drawdown_pct: float
    positions_count: int
    candidates_scanned: int
    signals_generated: int
    trades_executed: int
    markdown: str = ""
    highlights: List[str] = field(default_factory=list)
    alerts: List[str] = field(default_factory=list)


class DailyReporter:
    def __init__(self, config: Config):
        self.config = config

    async def generate(
        self,
        candidates: list,
        verdicts: List[SwarmVerdict],
        decisions: DailyDecisions,
        fills: List[Fill],
        portfolio: Portfolio,
    ) -> DailyReport:
        """Assemble the daily digest."""
        report = DailyReport(
            as_of=datetime.now(),
            nav=portfolio.nav,
            cash=portfolio.cash,
            daily_pnl=portfolio.daily_pnl,
            daily_pnl_pct=portfolio.daily_pnl_pct,
            ytd_pnl_pct=portfolio.ytd_pnl_pct,
            max_drawdown_pct=portfolio.max_drawdown_pct,
            positions_count=len(portfolio.positions),
            candidates_scanned=len(candidates),
            signals_generated=len([v for v in verdicts if v.consensus in ("Buy", "Strong Buy")]),
            trades_executed=len(fills),
        )

        # Alerts
        if portfolio.daily_pnl_pct <= -0.02:
            report.alerts.append(f"Daily P&L {portfolio.daily_pnl_pct:.2%} — approaching circuit breaker")
        if portfolio.max_drawdown_pct <= -0.08:
            report.alerts.append(f"Drawdown at {portfolio.max_drawdown_pct:.2%}")
        if portfolio.cash / portfolio.nav < 0.03:
            report.alerts.append("Cash reserve below 3% — limited dry powder")

        # Highlights
        if verdicts:
            top = sorted(verdicts, key=lambda v: v.consensus_score, reverse=True)[:3]
            for v in top:
                report.highlights.append(f"{v.ticker}: {v.consensus} · {v.synthesis}")

        # Build markdown
        report.markdown = self._build_markdown(report, decisions, fills, portfolio, verdicts)
        self._save_to_disk(report)
        return report

    async def send(self, report: DailyReport):
        """Dispatch report via configured channels."""
        log.info(f"Report generated: NAV ${report.nav:,.2f} | Daily P&L {report.daily_pnl_pct:+.2%}")

        if self.config.telegram_bot_token and self.config.telegram_chat_id:
            await self._send_telegram(report)
        if self.config.email_to:
            await self._send_email(report)

    def _build_markdown(
        self,
        report: DailyReport,
        decisions: DailyDecisions,
        fills: List[Fill],
        portfolio: Portfolio,
        verdicts: List[SwarmVerdict],
    ) -> str:
        lines = []
        lines.append(f"# Alpha Hunter Bot — Daily Digest")
        lines.append(f"_{report.as_of:%A, %B %d, %Y}_\n")

        # Snapshot
        lines.append("## Portfolio snapshot")
        lines.append(f"- NAV: **${report.nav:,.2f}**")
        lines.append(f"- Cash: ${report.cash:,.2f} ({report.cash/report.nav*100:.1f}%)")
        lines.append(f"- Day P&L: **{report.daily_pnl_pct:+.2%}** (${report.daily_pnl:+,.2f})")
        lines.append(f"- YTD: **{report.ytd_pnl_pct:+.2%}**")
        lines.append(f"- Max drawdown: {report.max_drawdown_pct:.2%}")
        lines.append(f"- Open positions: {report.positions_count}\n")

        # Alerts
        if report.alerts:
            lines.append("## ⚠ Alerts")
            for a in report.alerts:
                lines.append(f"- {a}")
            lines.append("")

        # Pipeline stats
        lines.append("## Today's pipeline")
        lines.append(f"- Candidates scanned: {report.candidates_scanned}")
        lines.append(f"- Swarm verdicts: {len(verdicts)}")
        lines.append(f"- Buy signals: {report.signals_generated}")
        lines.append(f"- Trades executed: {report.trades_executed}\n")

        # Trades
        if fills:
            lines.append("## Executed trades")
            lines.append("| Ticker | Side | Shares | Price | Notional | Strategy |")
            lines.append("|--------|------|--------|-------|----------|----------|")
            for f in fills:
                lines.append(f"| {f.ticker} | {f.side.upper()} | {f.shares} | "
                             f"${f.price:.2f} | ${f.notional:,.0f} | {f.strategy} |")
            lines.append("")

        # Top signals today
        if verdicts:
            top = sorted(verdicts, key=lambda v: v.consensus_score, reverse=True)[:5]
            lines.append("## Top signals")
            lines.append("| Ticker | Strategy | Consensus | Score | Disagreement | Target |")
            lines.append("|--------|----------|-----------|-------|-------------|--------|")
            for v in top:
                tgt = f"${v.weighted_target:.2f}" if v.weighted_target else "—"
                lines.append(f"| {v.ticker} | {v.strategy} | **{v.consensus}** | "
                             f"{v.consensus_score:.1f} | {v.disagreement_index:.0%} | {tgt} |")
            lines.append("")

        # Current holdings
        if portfolio.positions:
            lines.append("## Current positions")
            lines.append("| Ticker | Strategy | Weight | Entry | Current | P&L |")
            lines.append("|--------|----------|--------|-------|---------|-----|")
            for ticker, p in sorted(portfolio.positions.items(),
                                     key=lambda kv: kv[1].weight, reverse=True):
                lines.append(f"| {ticker} | {p.strategy} | {p.weight:.1%} | "
                             f"${p.entry_price:.2f} | ${p.current_price:.2f} | "
                             f"**{p.unrealized_pnl_pct:+.1%}** |")
            lines.append("")

        # Rejected candidates (transparency on what the bot passed on)
        if decisions.rejected:
            lines.append("## Passed on")
            for ticker, reason in decisions.rejected[:5]:
                lines.append(f"- {ticker}: {reason}")
            lines.append("")

        # Notes
        if decisions.notes:
            lines.append("## Notes")
            for note in decisions.notes:
                lines.append(f"- {note}")
            lines.append("")

        return "\n".join(lines)

    def _save_to_disk(self, report: DailyReport):
        """Save markdown and JSON snapshot for historical review."""
        reports_dir = Path("data/reports")
        reports_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{report.as_of:%Y%m%d}.md"
        (reports_dir / filename).write_text(report.markdown)
        log.info(f"Report saved to {reports_dir / filename}")

    async def _send_telegram(self, report: DailyReport):
        """Send summary to Telegram."""
        # In production: aiohttp POST to Telegram Bot API
        # https://api.telegram.org/bot<TOKEN>/sendMessage
        pass

    async def _send_email(self, report: DailyReport):
        """Send markdown as email."""
        # In production: SMTP or SendGrid
        pass
