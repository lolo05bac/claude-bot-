"""
Configuration loader. Loads YAML + env vars into a typed Config object.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml


@dataclass
class StrategyAllocation:
    alpha_hunter: float = 0.40
    quality: float = 0.30
    swing: float = 0.15
    event_driven: float = 0.10
    cash_reserve: float = 0.05


@dataclass
class PositionLimits:
    max_single_position: float = 0.15
    max_sector_exposure: float = 0.30
    max_alpha_positions: int = 6
    max_quality_positions: int = 4
    max_swing_positions: int = 5
    max_event_positions: int = 3


@dataclass
class RiskLimits:
    daily_loss_circuit_breaker: float = -0.03
    max_drawdown_alert: float = -0.10
    max_drawdown_halt: float = -0.20
    portfolio_beta_cap: float = 1.5
    max_correlation_cluster: float = 0.70


@dataclass
class APIKeys:
    polygon: Optional[str] = None
    alpaca_key: Optional[str] = None
    alpaca_secret: Optional[str] = None
    alpaca_base_url: str = "https://paper-api.alpaca.markets"
    anthropic: Optional[str] = None
    quiver: Optional[str] = None
    benzinga: Optional[str] = None


@dataclass
class Config:
    # Capital
    starting_capital: float = 100_000.0
    paper_trading: bool = True
    auto_approve: bool = False  # human-in-the-loop gate for live trading

    # Universe
    universe: str = "russell_3000"
    min_price: float = 1.0
    min_avg_volume: int = 500_000
    min_market_cap: float = 200_000_000  # $200M min

    # Strategy knobs
    allocation: StrategyAllocation = field(default_factory=StrategyAllocation)
    limits: PositionLimits = field(default_factory=PositionLimits)
    risk: RiskLimits = field(default_factory=RiskLimits)

    # Alpha Hunter scoring weights (must sum to 1.0)
    scoring_weights: dict = field(default_factory=lambda: {
        "valuation_gap": 0.20,
        "catalyst_clarity": 0.20,
        "revenue_growth": 0.15,
        "insider_signal": 0.15,
        "balance_sheet": 0.10,
        "moat": 0.10,
        "management": 0.05,
        "macro": 0.05,
    })

    # Minimum scores to trade
    min_alpha_hunter_score: float = 7.5
    min_quality_score: float = 7.8
    min_swing_score: float = 6.5
    min_event_driven_score: float = 7.0

    # LLM settings
    llm_model: str = "claude-opus-4-6"
    llm_model_cheap: str = "claude-haiku-4-5-20251001"  # for bulk scoring
    max_swarm_candidates: int = 12

    # API keys
    api: APIKeys = field(default_factory=APIKeys)

    # Notifications
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    email_to: Optional[str] = None

    @classmethod
    def load(cls, path: str) -> "Config":
        """Load config from YAML file. Env vars override YAML."""
        config_path = Path(path)
        raw = {}
        if config_path.exists():
            with open(config_path) as f:
                raw = yaml.safe_load(f) or {}

        config = cls()
        # Top-level scalars
        for key in ("starting_capital", "paper_trading", "auto_approve",
                    "universe", "min_price", "min_avg_volume", "min_market_cap",
                    "min_alpha_hunter_score", "min_quality_score",
                    "min_swing_score", "min_event_driven_score",
                    "llm_model", "llm_model_cheap", "max_swarm_candidates"):
            if key in raw:
                setattr(config, key, raw[key])

        # Nested dataclasses
        if "allocation" in raw:
            config.allocation = StrategyAllocation(**raw["allocation"])
        if "limits" in raw:
            config.limits = PositionLimits(**raw["limits"])
        if "risk" in raw:
            config.risk = RiskLimits(**raw["risk"])
        if "scoring_weights" in raw:
            config.scoring_weights = raw["scoring_weights"]

        # API keys: env vars take precedence (safer for secrets)
        config.api = APIKeys(
            polygon=os.getenv("POLYGON_API_KEY") or raw.get("api", {}).get("polygon"),
            alpaca_key=os.getenv("ALPACA_API_KEY") or raw.get("api", {}).get("alpaca_key"),
            alpaca_secret=os.getenv("ALPACA_API_SECRET") or raw.get("api", {}).get("alpaca_secret"),
            alpaca_base_url=raw.get("api", {}).get("alpaca_base_url", "https://paper-api.alpaca.markets"),
            anthropic=os.getenv("ANTHROPIC_API_KEY") or raw.get("api", {}).get("anthropic"),
            quiver=os.getenv("QUIVER_API_KEY") or raw.get("api", {}).get("quiver"),
            benzinga=os.getenv("BENZINGA_API_KEY") or raw.get("api", {}).get("benzinga"),
        )

        # Notifications
        config.telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN") or raw.get("telegram_bot_token")
        config.telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID") or raw.get("telegram_chat_id")
        config.email_to = raw.get("email_to")

        # Validation
        total_alloc = (config.allocation.alpha_hunter + config.allocation.quality +
                       config.allocation.swing + config.allocation.event_driven +
                       config.allocation.cash_reserve)
        if abs(total_alloc - 1.0) > 0.01:
            raise ValueError(f"Strategy allocations must sum to 1.0, got {total_alloc}")

        return config
