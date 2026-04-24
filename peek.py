import asyncio
from src.config import Config
from src.ingestion import MarketDataIngestor
from src.prefilter import QuantPreFilter

async def peek():
    config = Config.load("config/config.yaml")
    ingestor = MarketDataIngestor(config)
    data = await ingestor.fetch_all()
    pf = QuantPreFilter(config)
    candidates = pf.screen(data)
    print()
    print("TOP 20 CANDIDATES BY SCREENS TRIGGERED:")
    print("-" * 70)
    ranked = sorted(candidates, key=lambda c: len(c.triggered_screens), reverse=True)
    for c in ranked[:20]:
        s = c.snapshot
        rsi = f"{s.rsi_14:.0f}" if s.rsi_14 else "n/a"
        si = f"{s.short_interest_pct:.1f}%" if s.short_interest_pct else "n/a"
        screens = ", ".join(c.triggered_screens)
        print(f"  {c.ticker:6s} | ${s.price:>8.2f} | RSI {rsi:>4s} | Short {si:>6s} | {screens}")

asyncio.run(peek())
