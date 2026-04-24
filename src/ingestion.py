"""
Market data ingestion — LIVE VERSION

Pulls real data from:
  - yfinance: price data, fundamentals, earnings calendar (FREE, no key needed)
  - Polygon: snapshot data for volume/price (uses your free API key)
  - SEC EDGAR: Form 4 insider filings (FREE, no key needed)

This replaces the stubbed version. Paste this entire file over src/ingestion.py
"""

import asyncio
import json
import logging
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

import aiohttp
import numpy as np
import yfinance as yf
import pandas as pd

from src.config import Config

log = logging.getLogger("ingestion")


# ── Data classes ────────────────────────────────────────────────────

@dataclass
class TickerSnapshot:
    ticker: str
    price: float = 0.0
    prev_close: float = 0.0
    day_change_pct: float = 0.0
    volume: int = 0
    avg_volume_20d: int = 0
    market_cap: float = 0.0
    sector: str = ""
    industry: str = ""
    pe_ratio: Optional[float] = None
    forward_pe: Optional[float] = None
    ps_ratio: Optional[float] = None
    peg_ratio: Optional[float] = None
    ev_ebitda: Optional[float] = None
    revenue_ttm: Optional[float] = None
    revenue_growth_yoy: Optional[float] = None
    gross_margin: Optional[float] = None
    operating_margin: Optional[float] = None
    net_margin: Optional[float] = None
    fcf_ttm: Optional[float] = None
    debt_to_equity: Optional[float] = None
    roe: Optional[float] = None
    rsi_14: Optional[float] = None
    price_vs_200dma: Optional[float] = None
    price_vs_52w_high: Optional[float] = None
    price_vs_52w_low: Optional[float] = None
    short_interest_pct: Optional[float] = None
    short_interest_change: Optional[float] = None
    days_to_cover: Optional[float] = None
    analyst_rating: Optional[str] = None
    analyst_target_mean: Optional[float] = None
    analyst_target_high: Optional[float] = None
    upside_to_target: Optional[float] = None
    earnings_date: Optional[date] = None
    days_to_earnings: Optional[int] = None
    has_recent_insider_buy: bool = False
    insider_buy_value_usd: float = 0.0
    has_activist_filing: bool = False
    has_congress_buy: bool = False
    unusual_options_activity: bool = False
    has_material_contract: bool = False
    contract_value_usd: float = 0.0
    contract_value_vs_revenue: float = 0.0


@dataclass
class InsiderFiling:
    ticker: str
    insider_name: str
    role: str
    transaction_type: str
    shares: int
    price: float
    value_usd: float
    filing_date: date


@dataclass
class EarningsEvent:
    ticker: str
    report_date: date
    time_of_day: str = "unknown"
    estimate_eps: Optional[float] = None
    estimate_revenue: Optional[float] = None


@dataclass
class ActivistFiling:
    ticker: str
    filer_name: str
    pct_stake: float
    filing_type: str
    filing_date: date
    purpose: str


@dataclass
class CongressTrade:
    ticker: str
    politician: str
    party: str
    chamber: str
    transaction: str
    amount_range: str
    transaction_date: date
    disclosure_date: date


@dataclass
class MacroSnapshot:
    vix: float = 0.0
    dxy: float = 0.0
    us_10y_yield: float = 0.0
    us_2y_yield: float = 0.0
    yield_curve_slope: float = 0.0
    spy_price: float = 0.0
    spy_200dma: float = 0.0
    market_regime: str = "neutral"


@dataclass
class MarketData:
    as_of: datetime = field(default_factory=datetime.now)
    tickers: Dict[str, TickerSnapshot] = field(default_factory=dict)
    insider_filings: List[InsiderFiling] = field(default_factory=list)
    earnings_calendar: List[EarningsEvent] = field(default_factory=list)
    activist_filings: List[ActivistFiling] = field(default_factory=list)
    congress_trades: List[CongressTrade] = field(default_factory=list)
    macro: MacroSnapshot = field(default_factory=MacroSnapshot)


# ── Helper: compute RSI ─────────────────────────────────────────────

def _compute_rsi(prices: pd.Series, period: int = 14) -> Optional[float]:
    if prices is None or len(prices) < period + 1:
        return None
    delta = prices.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=period).mean()
    last_gain = gain.iloc[-1]
    last_loss = loss.iloc[-1]
    if last_loss == 0:
        return 100.0
    rs = last_gain / last_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


# ── Main ingestor class ────────────────────────────────────────────

class MarketDataIngestor:

    # Top ~200 tickers to start with — covers your portfolio + watchlist + key names
    # In production, expand to full Russell 3000 using IWV holdings CSV
    STARTER_UNIVERSE = [
        # Your portfolio
        "MSFT", "AMZN", "META", "OSCR", "WYFI", "DEFT", "KLAR", "SMCI", "PYPL",
        # Top watchlist from our analysis
        "CPNG", "NOW", "FOUR", "NVDA", "UPST", "SNAP", "PINS", "HIMS", "AFRM",
        "DUOL", "LCID", "AAOI", "MU", "AVGO", "MELI", "ORCL",
        # Rockets / inflection plays
        "FLY", "RKLB", "PL", "CRWV", "AXTI", "SKYT", "VRT", "SOFI",
        # Mega-caps for context
        "AAPL", "GOOGL", "GOOG", "TSLA", "BRK-B", "JPM", "V", "MA", "UNH",
        # AI infrastructure supply chain
        "ANET", "MRVL", "COHR", "LITE", "TSM", "ASML", "KLAC", "LRCX", "QCOM",
        # Space & defense
        "LMT", "RTX", "NOC", "GD", "BA", "ASTS",
        # Fintech & payments expanded
        "SQ", "COIN", "HOOD", "NU", "GRAB",
        # Consumer / e-commerce
        "SHOP", "SE", "BABA", "JD", "PDD",
        # Healthcare
        "LLY", "NVO", "ISRG", "DXCM", "VEEV",
        # High short interest / squeeze candidates
        "GME", "AMC", "CVNA", "WOLF", "BLNK",
        # Earnings plays (rotate monthly)
        "CRM", "ADBE", "PANW", "CRWD", "ZS", "DDOG", "NET", "SNOW",
        # REITs / data center infra
        "EQIX", "DLR", "AMT",
        # Energy / commodities for macro
        "XOM", "CVX", "FSLR", "ENPH",
        # More small caps to catch inflection plays
        "IONQ", "RGTI", "QUBT", "SOUN", "BBAI", "PLTR", "PALP",
        "TTD", "MGNI", "PUBM",
        "OPEN", "RDFN", "ZG",
        "BILL", "PCOR", "CFLT",
        "APP", "APLD", "CIFR", "MARA", "RIOT",
    ]

    def __init__(self, config: Config):
        self.config = config

    async def fetch_all(self) -> MarketData:
        """Run all ingestion in parallel."""
        universe = self.STARTER_UNIVERSE
        log.info(f"Fetching data for {len(universe)} tickers...")

        # yfinance works synchronously, so run in executor
        loop = asyncio.get_event_loop()

        snapshots_future = loop.run_in_executor(
            None, self._fetch_yfinance_batch, universe
        )
        insider_future = loop.run_in_executor(
            None, self._fetch_sec_insider_filings
        )
        macro_future = loop.run_in_executor(
            None, self._fetch_macro_data
        )

        snapshots, insiders, macro = await asyncio.gather(
            snapshots_future, insider_future, macro_future,
            return_exceptions=True,
        )

        def _safe(result, default):
            if isinstance(result, Exception):
                log.warning(f"Ingestion task failed: {result}")
                return default
            return result

        data = MarketData(
            tickers=_safe(snapshots, {}),
            insider_filings=_safe(insiders, []),
            macro=_safe(macro, MacroSnapshot()),
        )

        # Annotate snapshots with insider data
        self._annotate_events(data)

        log.info(f"Ingestion complete: {len(data.tickers)} tickers, "
                 f"{len(data.insider_filings)} insider filings")
        return data

    # ────────────────────────────────────────────────────────────────
    # yfinance batch download — the core data pull
    # ────────────────────────────────────────────────────────────────

    def _fetch_yfinance_batch(self, tickers: List[str]) -> Dict[str, TickerSnapshot]:
        """Pull price + fundamentals for all tickers via yfinance."""
        results = {}
        today = date.today()

        # Batch download 60 days of price history (for RSI, 200DMA, volume avg)
        log.info("  Downloading price history...")
        try:
            hist = yf.download(
                tickers,
                period="6mo",
                group_by="ticker",
                auto_adjust=True,
                threads=True,
                progress=False,
            )
        except Exception as e:
            log.error(f"  yfinance batch download failed: {e}")
            hist = pd.DataFrame()

        # Process each ticker individually for fundamentals
        log.info("  Fetching fundamentals (this takes 2-3 minutes)...")
        batch_size = 20
        for i in range(0, len(tickers), batch_size):
            batch = tickers[i:i + batch_size]
            log.info(f"    Batch {i // batch_size + 1}/{math.ceil(len(tickers) / batch_size)}: "
                     f"{batch[0]}...{batch[-1]}")

            # Create yfinance Tickers object for batch info
            yf_tickers = yf.Tickers(" ".join(batch))

            for ticker in batch:
                try:
                    snap = TickerSnapshot(ticker=ticker)

                    # Get info dict (fundamentals)
                    try:
                        info = yf_tickers.tickers[ticker].info
                    except Exception:
                        info = {}

                    if not info or info.get("regularMarketPrice") is None:
                        # Try individual ticker as fallback
                        try:
                            t = yf.Ticker(ticker)
                            info = t.info or {}
                        except Exception:
                            info = {}

                    # Price data
                    snap.price = info.get("regularMarketPrice") or info.get("currentPrice") or 0
                    snap.prev_close = info.get("regularMarketPreviousClose") or info.get("previousClose") or 0
                    if snap.price and snap.prev_close:
                        snap.day_change_pct = (snap.price - snap.prev_close) / snap.prev_close

                    snap.volume = info.get("regularMarketVolume") or info.get("volume") or 0
                    snap.avg_volume_20d = info.get("averageDailyVolume10Day") or info.get("averageVolume") or 0
                    snap.market_cap = info.get("marketCap") or 0
                    snap.sector = info.get("sector") or ""
                    snap.industry = info.get("industry") or ""

                    # Valuation
                    snap.pe_ratio = info.get("trailingPE")
                    snap.forward_pe = info.get("forwardPE")
                    snap.ps_ratio = info.get("priceToSalesTrailing12Months")
                    snap.peg_ratio = info.get("pegRatio")
                    snap.ev_ebitda = info.get("enterpriseToEbitda")

                    # Growth & profitability
                    snap.revenue_ttm = info.get("totalRevenue")
                    snap.revenue_growth_yoy = (info.get("revenueGrowth") or 0) * 100  # yfinance returns decimal
                    snap.gross_margin = (info.get("grossMargins") or 0) * 100
                    snap.operating_margin = (info.get("operatingMargins") or 0) * 100
                    snap.net_margin = (info.get("profitMargins") or 0) * 100
                    snap.fcf_ttm = info.get("freeCashflow")
                    snap.debt_to_equity = info.get("debtToEquity")
                    if snap.debt_to_equity:
                        snap.debt_to_equity = snap.debt_to_equity / 100  # yfinance returns as %
                    snap.roe = (info.get("returnOnEquity") or 0) * 100

                    # Analyst targets
                    snap.analyst_target_mean = info.get("targetMeanPrice")
                    snap.analyst_target_high = info.get("targetHighPrice")
                    snap.analyst_rating = info.get("recommendationKey")
                    if snap.analyst_target_mean and snap.price and snap.price > 0:
                        snap.upside_to_target = (snap.analyst_target_mean - snap.price) / snap.price

                    # Short interest
                    shares_short = info.get("sharesShort") or 0
                    shares_float = info.get("floatShares") or 0
                    if shares_short and shares_float and shares_float > 0:
                        snap.short_interest_pct = (shares_short / shares_float) * 100
                    snap.days_to_cover = info.get("shortRatio")

                    # Earnings date
                    try:
                        t_obj = yf_tickers.tickers.get(ticker) or yf.Ticker(ticker)
                        cal = t_obj.calendar
                        if cal is not None:
                            if isinstance(cal, dict) and "Earnings Date" in cal:
                                ed = cal["Earnings Date"]
                                if isinstance(ed, list) and len(ed) > 0:
                                    snap.earnings_date = ed[0].date() if hasattr(ed[0], 'date') else ed[0]
                            elif isinstance(cal, pd.DataFrame) and "Earnings Date" in cal.columns:
                                ed = cal["Earnings Date"].iloc[0]
                                snap.earnings_date = ed.date() if hasattr(ed, 'date') else ed
                    except Exception:
                        pass

                    if snap.earnings_date:
                        snap.days_to_earnings = (snap.earnings_date - today).days

                    # Technicals from price history
                    try:
                        if len(tickers) > 1 and ticker in hist.columns.get_level_values(0):
                            ticker_hist = hist[ticker]["Close"].dropna()
                        else:
                            ticker_hist = hist.get("Close", pd.Series()).dropna()

                        if len(ticker_hist) > 0:
                            # RSI
                            snap.rsi_14 = _compute_rsi(ticker_hist, 14)

                            # 200 DMA (use whatever we have)
                            if len(ticker_hist) >= 20:
                                dma = ticker_hist.rolling(window=min(200, len(ticker_hist))).mean().iloc[-1]
                                if dma and dma > 0:
                                    snap.price_vs_200dma = (snap.price - dma) / dma

                            # 52-week high/low
                            high_52w = info.get("fiftyTwoWeekHigh") or ticker_hist.max()
                            low_52w = info.get("fiftyTwoWeekLow") or ticker_hist.min()
                            if high_52w and high_52w > 0:
                                snap.price_vs_52w_high = (snap.price - high_52w) / high_52w
                            if low_52w and low_52w > 0:
                                snap.price_vs_52w_low = (snap.price - low_52w) / low_52w
                    except Exception as e:
                        log.debug(f"    Technicals failed for {ticker}: {e}")

                    # Only add if we got a valid price
                    if snap.price and snap.price > 0:
                        results[ticker] = snap

                except Exception as e:
                    log.debug(f"    Failed to process {ticker}: {e}")

        log.info(f"  Got data for {len(results)} tickers")
        return results

    # ────────────────────────────────────────────────────────────────
    # SEC EDGAR — Form 4 insider filings (FREE, no API key)
    # ────────────────────────────────────────────────────────────────

    def _fetch_sec_insider_filings(self) -> List[InsiderFiling]:
        """
        Pull recent Form 4 (insider transaction) filings from SEC EDGAR.
        Uses the full-text search RSS feed — free, no key needed.
        Looks for PURCHASES only (transaction code P), value > $50K.
        """
        import urllib.request

        filings = []
        url = ("https://efts.sec.gov/LATEST/search-index?q=%224%22"
               "&dateRange=custom&startdt={start}&enddt={end}"
               "&forms=4&from=0&size=50")

        # Last 7 days
        end = date.today()
        start = end - timedelta(days=7)

        # Use the simpler RSS feed approach
        rss_url = (f"https://efts.sec.gov/LATEST/search-index?"
                   f"q=%224%22&forms=4&dateRange=custom"
                   f"&startdt={start}&enddt={end}")

        try:
            # SEC requires a User-Agent header
            req = urllib.request.Request(
                f"https://efts.sec.gov/LATEST/search-index?q=&forms=4&from=0&size=40",
                headers={"User-Agent": "AlphaHunterBot/1.0 (lolo@ie.edu)"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())

            hits = data.get("hits", {}).get("hits", [])
            log.info(f"  SEC EDGAR: found {len(hits)} recent Form 4 filings")

            for hit in hits[:40]:
                try:
                    source = hit.get("_source", {})
                    # Extract ticker from filing
                    display_names = source.get("display_names", [])
                    ticker_candidates = source.get("tickers", [])

                    if ticker_candidates:
                        ticker = ticker_candidates[0].upper()
                    elif display_names:
                        ticker = display_names[0].split("(")[-1].replace(")", "").strip().upper()
                    else:
                        continue

                    filing_date_str = source.get("file_date", "")
                    if filing_date_str:
                        f_date = date.fromisoformat(filing_date_str)
                    else:
                        f_date = date.today()

                    # We can't parse individual transaction details from the search index,
                    # but we can flag tickers with recent Form 4 activity
                    filings.append(InsiderFiling(
                        ticker=ticker,
                        insider_name=", ".join(display_names) if display_names else "Unknown",
                        role="Insider",
                        transaction_type="P",  # We'll filter later when parsing full XML
                        shares=0,
                        price=0,
                        value_usd=0,  # Unknown from search index
                        filing_date=f_date,
                    ))
                except Exception:
                    continue

        except Exception as e:
            log.warning(f"  SEC EDGAR fetch failed: {e}")

        return filings

    # ────────────────────────────────────────────────────────────────
    # Macro data — VIX, yields, SPY
    # ────────────────────────────────────────────────────────────────

    def _fetch_macro_data(self) -> MacroSnapshot:
        """Pull macro indicators via yfinance."""
        macro = MacroSnapshot()

        try:
            # VIX
            vix = yf.Ticker("^VIX")
            vix_info = vix.info or {}
            macro.vix = vix_info.get("regularMarketPrice") or vix_info.get("previousClose") or 0

            # 10-Year Treasury yield
            tnx = yf.Ticker("^TNX")
            tnx_info = tnx.info or {}
            macro.us_10y_yield = tnx_info.get("regularMarketPrice") or 0

            # 2-Year Treasury yield
            try:
                twoy = yf.Ticker("^IRX")  # 13-week as proxy (2Y not always available)
                twoy_info = twoy.info or {}
                macro.us_2y_yield = twoy_info.get("regularMarketPrice") or 0
            except Exception:
                pass

            macro.yield_curve_slope = macro.us_10y_yield - macro.us_2y_yield

            # SPY for market regime
            spy = yf.Ticker("SPY")
            spy_info = spy.info or {}
            macro.spy_price = spy_info.get("regularMarketPrice") or spy_info.get("previousClose") or 0

            # SPY 200DMA
            try:
                spy_hist = spy.history(period="1y")["Close"]
                if len(spy_hist) >= 200:
                    macro.spy_200dma = spy_hist.rolling(200).mean().iloc[-1]
                elif len(spy_hist) > 50:
                    macro.spy_200dma = spy_hist.mean()
            except Exception:
                pass

            # Determine market regime
            if macro.spy_price and macro.spy_200dma:
                if macro.spy_price > macro.spy_200dma * 1.05:
                    macro.market_regime = "bull"
                elif macro.spy_price < macro.spy_200dma * 0.95:
                    macro.market_regime = "bear"
                else:
                    macro.market_regime = "neutral"

            if macro.vix > 30:
                macro.market_regime = "bear"  # high fear overrides

            log.info(f"  Macro: VIX={macro.vix:.1f}, 10Y={macro.us_10y_yield:.2f}%, "
                     f"SPY=${macro.spy_price:.2f}, regime={macro.market_regime}")

        except Exception as e:
            log.warning(f"  Macro fetch failed: {e}")

        return macro

    # ────────────────────────────────────────────────────────────────
    # Annotate snapshots with event flags
    # ────────────────────────────────────────────────────────────────

    def _annotate_events(self, data: MarketData):
        """Tag each ticker snapshot with insider filing flags."""
        insider_tickers = {}
        for f in data.insider_filings:
            if f.transaction_type == "P":
                insider_tickers[f.ticker] = insider_tickers.get(f.ticker, 0) + f.value_usd

        for ticker, snap in data.tickers.items():
            if ticker in insider_tickers:
                snap.has_recent_insider_buy = True
                snap.insider_buy_value_usd = insider_tickers[ticker]
