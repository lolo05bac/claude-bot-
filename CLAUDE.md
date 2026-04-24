# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

All API keys go in env vars — never in `config/config.yaml`:
```bash
export ANTHROPIC_API_KEY="sk-ant-..."
export ALPACA_API_KEY="..." ALPACA_API_SECRET="..."
export POLYGON_API_KEY="..."
```

## Running the bot

| Script | Purpose | Cost |
|--------|---------|------|
| `python main.py` | Full scaffold (stubbed data, dry-run) | ~$0 |
| `python run_v3.py` | Market scanner via Finviz, 6-agent swarm, top ~80 | ~$0.30/run |
| `python run_v4.py` | Full pipeline — 200 candidates, 10-agent debate + megaprompt | ~$20/run |

## Testing & linting

```bash
pytest                        # all tests
pytest tests/test_foo.py      # single file
ruff check src/               # lint
black src/                    # format
```

## Architecture

The pipeline runs as 7 sequential stages (see `main.py:AlphaHunterBot.run_daily_cycle`):

1. **Ingestion** (`src/ingestion.py`) — fetches OHLCV (Polygon), Form 4 insider filings (SEC EDGAR), congressional trades (Quiver), earnings calendar (Benzinga). Most fetchers are stubbed and need real API wiring.

2. **Pre-filter** (`src/prefilter.py`) — mechanical screens reduce Russell 3000 → ~400 candidates using valuation, momentum, and insider cluster signals.

3. **Strategy engines** (`src/strategies.py`) — 4 engines run in parallel via `asyncio.gather`: `AlphaHunterEngine`, `SwingEngine`, `QualityEngine`, `EventDrivenEngine`. Scores are merged and ranked by `_merge_and_rank`.

4. **Swarm council** (`src/swarm.py`) — top 12 candidates face 6 Claude agents (value, growth, smart money, contrarian, macro, quant), each with its own system prompt. A moderator synthesises weighted consensus + disagreement index. `SwarmCouncil._run_agent()` is stubbed — the real Anthropic SDK call is commented in place.

5. **Portfolio manager** (`src/portfolio_manager.py`) — enforces position limits, sector caps (30%), circuit breakers (-3% daily halt, -20% drawdown halt). `_get_sector()` needs a GICS mapping table.

6. **Executor** (`src/executor.py`) — paper mode calls Alpaca paper API; live mode requires `auto_approve: true` or a Telegram/email gate. `submit_live()` is stubbed.

7. **Reporter** (`src/reporter.py`) — produces a markdown digest to `data/reports/`, optionally pushes to Telegram/email.

**`src/v5/`** contains newer modular research components (insider tracking, catalyst analysis, attribution, megaprompt) used by `run_v4.py`. These are not yet integrated into `main.py`.

## Key config knobs (`config/config.yaml`)

- `paper_trading: true` — always start here
- `auto_approve: false` — requires explicit daily approval for live orders
- `llm_model` / `llm_model_cheap` — Opus for synthesis, Haiku for bulk agent calls
- `scoring_weights` — tune Alpha Hunter signal weights here, not in code
- `risk.daily_loss_circuit_breaker` / `risk.max_drawdown_halt` — non-negotiable safety rails
