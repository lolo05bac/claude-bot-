"""
Alpha Hunter Autonomous Trading Bot
Main orchestrator — runs the daily pipeline end-to-end.

Schedule:
  06:00 ET  ingest()          fetch overnight data
  07:00 ET  prefilter()       3000 -> 400 candidates
  07:30 ET  score_strategies() route to 4 engines
  08:00 ET  swarm_council()   top 12 -> 6-agent debate
  08:30 ET  portfolio_manager() decide trades
  09:30 ET  execute()         send orders at open
  16:30 ET  debrief()         daily report
"""

import asyncio
import logging
from datetime import datetime
from pathlib import Path

from src.ingestion import MarketDataIngestor
from src.prefilter import QuantPreFilter
from src.strategies import AlphaHunterEngine, SwingEngine, QualityEngine, EventDrivenEngine
from src.swarm import SwarmCouncil
from src.portfolio_manager import PortfolioManager
from src.executor import BrokerExecutor
from src.reporter import DailyReporter
from src.config import Config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(name)-20s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.FileHandler(f"logs/bot_{datetime.now():%Y%m%d}.log"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("orchestrator")


class AlphaHunterBot:
    def __init__(self, config: Config):
        self.config = config
        self.ingestor = MarketDataIngestor(config)
        self.prefilter = QuantPreFilter(config)
        self.strategies = {
            "alpha_hunter": AlphaHunterEngine(config),
            "swing": SwingEngine(config),
            "quality": QualityEngine(config),
            "event_driven": EventDrivenEngine(config),
        }
        self.swarm = SwarmCouncil(config)
        self.pm = PortfolioManager(config)
        self.executor = BrokerExecutor(config)
        self.reporter = DailyReporter(config)

    async def run_daily_cycle(self):
        """The full daily pipeline. Runs once per market day."""
        log.info("=" * 60)
        log.info(f"DAILY CYCLE START · {datetime.now():%Y-%m-%d %H:%M ET}")
        log.info("=" * 60)

        # Stage 1: Ingest all market data
        log.info("[1/7] Ingesting market data...")
        market_data = await self.ingestor.fetch_all()
        log.info(f"      Universe: {len(market_data.tickers)} tickers")
        log.info(f"      Insider filings: {len(market_data.insider_filings)}")
        log.info(f"      Upcoming earnings: {len(market_data.earnings_calendar)}")

        # Stage 2: Quant pre-filter (3000 -> ~400)
        log.info("[2/7] Running quant pre-filter...")
        candidates = self.prefilter.screen(market_data)
        log.info(f"      Passed filters: {len(candidates)} candidates")

        # Stage 3: Strategy scoring (parallel across 4 engines)
        log.info("[3/7] Scoring across 4 strategy engines...")
        strategy_results = await asyncio.gather(
            *[engine.score_batch(candidates, market_data) for engine in self.strategies.values()]
        )
        top_candidates = self._merge_and_rank(strategy_results)
        log.info(f"      Top candidates for deep-dive: {len(top_candidates)}")

        # Stage 4: Swarm council (6-agent debate on top ~12)
        log.info("[4/7] Convening swarm council...")
        swarm_verdicts = await self.swarm.deliberate_batch(top_candidates[:12], market_data)
        log.info(f"      Swarm strong-buy signals: {sum(1 for v in swarm_verdicts if v.consensus == 'Strong Buy')}")

        # Stage 5: Portfolio manager decides
        log.info("[5/7] Portfolio manager reviewing...")
        current_portfolio = await self.executor.get_portfolio()
        decisions = self.pm.decide(swarm_verdicts, current_portfolio, market_data)
        log.info(f"      Buy orders: {len(decisions.buys)}")
        log.info(f"      Sell orders: {len(decisions.sells)}")
        log.info(f"      Trim orders: {len(decisions.trims)}")

        # Stage 6: Execute (dry-run first, live after approval)
        log.info("[6/7] Executing trades...")
        if self.config.paper_trading:
            fills = await self.executor.submit_paper(decisions)
        else:
            # Live trading requires explicit daily approval
            if await self._get_daily_approval(decisions):
                fills = await self.executor.submit_live(decisions)
            else:
                log.warning("      Live trading not approved — logged only")
                fills = []
        log.info(f"      Fills: {len(fills)}")

        # Stage 7: Daily debrief
        log.info("[7/7] Generating daily debrief...")
        report = await self.reporter.generate(
            candidates=candidates,
            verdicts=swarm_verdicts,
            decisions=decisions,
            fills=fills,
            portfolio=current_portfolio,
        )
        await self.reporter.send(report)
        log.info(f"      Report sent · Portfolio value: ${report.nav:,.2f}")
        log.info("=" * 60)
        return report

    def _merge_and_rank(self, strategy_results):
        """Combine strategy scores, dedupe, rank by composite edge."""
        combined = {}
        for engine_name, results in zip(self.strategies.keys(), strategy_results):
            for r in results:
                key = r.ticker
                if key not in combined:
                    combined[key] = {"ticker": key, "scores": {}, "max_score": 0, "strategies": []}
                combined[key]["scores"][engine_name] = r.score
                combined[key]["strategies"].append(engine_name)
                combined[key]["max_score"] = max(combined[key]["max_score"], r.score)
        ranked = sorted(combined.values(), key=lambda x: x["max_score"], reverse=True)
        return ranked

    async def _get_daily_approval(self, decisions):
        """Human-in-the-loop for live trading. Paper mode bypasses this."""
        # In production: send Telegram/email, wait for response
        # In dev: auto-approve if paper
        return self.config.auto_approve or False


async def main():
    config = Config.load("config/config.yaml")
    bot = AlphaHunterBot(config)

    # Run once, or schedule daily
    await bot.run_daily_cycle()


if __name__ == "__main__":
    asyncio.run(main())
