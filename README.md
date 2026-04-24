# Alpha Hunter Autonomous Trading Bot

An automated system that scans the Russell 3000 daily, runs four strategies in parallel, stress-tests the top candidates through a 6-agent AI council, and produces trade signals with full risk management.

**Status:** Scaffold complete. All pipeline stages wired. API integrations are stubbed and need your keys to go live.

---

## What it does, every market day

1. **06:00 ET — Ingest** overnight price action, Form 4 insider filings, 13D/13G activist stakes, congressional STOCK Act trades, unusual options flow, short interest, earnings calendar
2. **07:00 ET — Pre-filter** 3000 names down to ~400 using mechanical screens (valuation, momentum, insider clusters, squeeze setups, earnings proximity)
3. **07:30 ET — Score** every candidate across 4 strategy engines (Alpha Hunter, Swing, Quality, Event-Driven)
4. **08:00 ET — Swarm council** — top 12 candidates face a 6-agent AI panel (Value, Growth, Smart Money, Contrarian, Macro, Quant). Weighted consensus + disagreement index computed.
5. **08:30 ET — PM review** — portfolio manager layer checks position limits, sector concentration, correlation, cash reserve, risk circuit breakers
6. **09:30 ET — Execute** via Alpaca API (paper or live) with bracket orders (stop-loss + take-profit attached)
7. **16:30 ET — Debrief** — full markdown report: P&L, new signals, thesis updates, risk metrics, alerts

---

## Project structure

```
alpha_bot/
├── main.py                     Orchestrator — the daily cycle
├── requirements.txt
├── config/
│   └── config.yaml             All parameters — edit here, not in code
├── src/
│   ├── config.py               Typed config loader (YAML + env vars)
│   ├── ingestion.py            Market data pulls (Polygon, SEC, Quiver, Benzinga)
│   ├── prefilter.py            Mechanical screens — 3000 → 400
│   ├── strategies.py           4 engines: AlphaHunter, Swing, Quality, EventDriven
│   ├── swarm.py                6-agent AI council with weighted consensus
│   ├── portfolio_manager.py    PM layer — sizing, limits, circuit breakers
│   ├── executor.py             Alpaca integration — paper + live modes
│   └── reporter.py             Daily digest (markdown, Telegram, email)
├── data/
│   ├── trade_log.csv           Every fill, forever
│   └── reports/                Daily markdown digests
├── logs/
│   └── bot_YYYYMMDD.log
└── notebooks/                  Jupyter for backtesting & research
```

---

## Setup

### 1. Environment

```bash
cd alpha_bot
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. API keys

Put them in your shell, not in config files checked into git:

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
export ALPACA_API_KEY="..."
export ALPACA_API_SECRET="..."
export POLYGON_API_KEY="..."
export QUIVER_API_KEY="..."          # optional — for congressional trades
export BENZINGA_API_KEY="..."        # optional — for earnings calendar
export TELEGRAM_BOT_TOKEN="..."      # optional — for daily digest
export TELEGRAM_CHAT_ID="..."
```

**Required minimum:** Anthropic + Alpaca + Polygon.
Without Quiver you lose congressional trades. Without Benzinga you fall back to a generic earnings calendar.

### 3. Alpaca paper account

1. Sign up at https://alpaca.markets — the paper account is free
2. Grab the paper API keys
3. Confirm `paper_trading: true` in `config/config.yaml`
4. **Paper-trade for at least 3 months before switching to live**

### 4. Dry run

```bash
python main.py
```

You'll see the full pipeline run with stubbed data. Pipe output to a file to review:

```bash
python main.py 2>&1 | tee logs/dryrun_$(date +%F).log
```

---

## Daily scheduling

### Option A — cron (macOS/Linux)

```cron
# runs Mon-Fri at 06:00 ET — your crontab must be in ET
0 6 * * 1-5 cd /path/to/alpha_bot && ./.venv/bin/python main.py >> logs/cron.log 2>&1
```

### Option B — GitHub Actions

Free tier gives you enough minutes. Create `.github/workflows/daily.yml`:

```yaml
name: Daily run
on:
  schedule:
    - cron: '0 10 * * 1-5'
  workflow_dispatch:
jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install -r requirements.txt
      - run: python main.py
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
          ALPACA_API_KEY: ${{ secrets.ALPACA_API_KEY }}
          ALPACA_API_SECRET: ${{ secrets.ALPACA_API_SECRET }}
          POLYGON_API_KEY: ${{ secrets.POLYGON_API_KEY }}
```

### Option C — a tiny VPS

$5/month Hetzner or DigitalOcean droplet running the cron from Option A. Most professional setup; keeps logs and historical data in one place.

---

## Hardening checklist before going live

These TODOs are the gap between "demonstration scaffold" and "runs your money":

- [ ] Wire `src/ingestion.py` Polygon calls for real OHLCV + fundamentals
- [ ] Parse SEC EDGAR Form 4 XML in `_fetch_insider_filings()` — this is the core alpha signal
- [ ] Parse 13D/13G filings in `_fetch_activist_filings()`
- [ ] Integrate Quiver Quant API in `_fetch_congress_trades()`
- [ ] Replace the stub return in `SwarmCouncil._run_agent()` with the real Anthropic SDK call (code is commented in place)
- [ ] Add sector lookup in `PortfolioManager._get_sector()` — needs a GICS mapping table
- [ ] Wire Alpaca order submission in `BrokerExecutor.submit_live()` (code commented in place)
- [ ] Build the backtesting module in `notebooks/` to validate strategy weights on historical data
- [ ] Set up Telegram/email in `DailyReporter._send_telegram()` / `_send_email()`
- [ ] Add a `data/KILL_SWITCH` check at the top of `main.py` so you can halt trading with a flag file

---

## Strong safety opinions

1. **Paper for 90 days minimum.** No exceptions. You need enough cycles to catch the failure modes.
2. **`auto_approve: false` until you've watched it for weeks.** Every live trading day should require a yes from you — a Telegram button is the cleanest pattern.
3. **Size the first live deployment at 10% of target capital.** If the bot says it wants to deploy $10K on a position, deploy $1K. Scale up over months, not days.
4. **The circuit breakers are non-negotiable.** If daily P&L hits -3% it stops taking new positions. If drawdown hits -20% it halts entirely. Both are already wired in `portfolio_manager.py`.
5. **Never override the LLM output without a written reason.** If the swarm says Hold, don't buy because "your gut" says otherwise. Either trust the system or don't run it.
6. **Keep a trade journal outside the bot.** Weekly review: which signals worked? Which didn't? Feed observations back into the scoring weights in config.

---

## Cost estimate — running the full daily pipeline

Assuming ~400 candidates prefiltered, top 12 to swarm (6 agents each = 72 LLM calls/day):

| Item | Cost/day | Cost/month |
|------|---------|-----------|
| Polygon.io Stocks Starter | — | $29 |
| Alpaca paper / live | — | $0 |
| Anthropic (Haiku for 72 agent calls + Opus for 12 synthesis calls) | ~$0.50 | ~$10 |
| Quiver Quant Premium (optional) | — | $30 |
| Benzinga (optional) | — | $20 |
| VPS | — | $5 |
| **Total** | | **~$65-95/mo** |

---

## What this bot is NOT

- Not a get-rich-quick machine. Expect 15-25% annual returns if it works well.
- Not set-and-forget. You need to review the weekly outputs and refine the scoring weights.
- Not a substitute for the Alpha Hunter framework — it's an automation of it. If the human framework doesn't make money on paper, the bot won't either.
- Not tested. This is a scaffold. You MUST backtest and paper-trade extensively.

---

## License

Private. Do not share API keys. Do not distribute without Lolo's permission.
