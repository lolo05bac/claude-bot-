"""
src/v5/research.py — Workstream B

Structured web research via Haiku. Replaces v4's `research_batch` which
scored signals by substring-matching LLM prose ("insider bought",
"contract", "upgrade"). v5 forces Haiku to return JSON and scores only
typed fields, so "no contract yet" stops firing CONTRACT and
"Elliott Smith" stops firing ACTIVIST.

Insider buying is owned by src/v5/insider.py (real EDGAR) and is NOT
inferred here — if this module hallucinates it, we ignore it.

Public API:
    research_ticker_structured(client, ticker, facts) -> dict
    score_structured(research, cfg) -> (score_delta, tags)
    ResearchCache                          per-day disk cache
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = _PROJECT_ROOT / "data" / "cache" / "research"


SCHEMA_EXAMPLE = {
    "activist_13d": {"present": False, "filer": None, "stake_pct": None, "date": None},
    "contracts": [],  # {customer, dollar_value, date}
    "analyst_actions": [],  # {firm, direction: "upgrade"|"downgrade"|"init", pt_from, pt_to, date}
    "social": {"platforms": [], "volume": "low", "sentiment": "neutral", "is_peak_hype": False},
    "upcoming_catalysts": [],  # {type, date, certainty: "scheduled"|"rumored"}
    "summary": "",
}


def _prompt(ticker: str, facts: dict) -> str:
    mc_b = (facts.get("market_cap", 0) or 0) / 1e9
    return f"""Research stock {ticker} (${facts.get("price", 0)}, {facts.get("sector", "")}, mkt cap ${mc_b:.1f}B).

Search the web for recent (last 30 days) news and return STRICT JSON matching this schema exactly:

{{
  "activist_13d": {{"present": bool, "filer": str|null, "stake_pct": float|null, "date": "YYYY-MM-DD"|null}},
  "contracts":    [{{"customer": str, "dollar_value": float|null, "date": "YYYY-MM-DD"}}],
  "analyst_actions": [{{"firm": str, "direction": "upgrade"|"downgrade"|"init", "pt_from": float|null, "pt_to": float|null, "date": "YYYY-MM-DD"}}],
  "social":       {{"platforms": [str], "volume": "low"|"moderate"|"high"|"extreme", "sentiment": "bear"|"neutral"|"bull", "is_peak_hype": bool}},
  "upcoming_catalysts": [{{"type": str, "date": "YYYY-MM-DD", "certainty": "scheduled"|"rumored"}}],
  "summary": str
}}

RULES:
- Only include confirmed, dated events with named sources. If uncertain, omit rather than invent.
- `contracts`: only include deals with an announced dollar value or clear customer + date. Skip "pursuing" or "in talks".
- `activist_13d`: `present: true` ONLY if an SEC 13D has been filed (not 13G, not rumored). Name the filer.
- `analyst_actions`: only real named firms with dated actions. Skip speculation.
- Do NOT include insider buying — that is tracked separately from SEC filings.
- `summary`: <= 120 words, plain English.

Return ONLY the JSON object. No prose outside it."""


def _extract_json(text: str) -> dict | None:
    """Pull the first top-level JSON object from a possibly chatty response."""
    if not text:
        return None
    # Fast path
    try:
        return json.loads(text)
    except Exception:
        pass
    # Find the widest {...} span and try
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _normalize(parsed: dict | None) -> dict:
    """Guarantee the schema shape so callers never KeyError."""
    if not isinstance(parsed, dict):
        parsed = {}
    out = json.loads(json.dumps(SCHEMA_EXAMPLE))  # deep copy
    for k in out:
        if k in parsed and parsed[k] is not None:
            out[k] = parsed[k]
    # Defensive: ensure list/dict types
    if not isinstance(out["contracts"], list):
        out["contracts"] = []
    if not isinstance(out["analyst_actions"], list):
        out["analyst_actions"] = []
    if not isinstance(out["upcoming_catalysts"], list):
        out["upcoming_catalysts"] = []
    if not isinstance(out["social"], dict):
        out["social"] = SCHEMA_EXAMPLE["social"].copy()
    if not isinstance(out["activist_13d"], dict):
        out["activist_13d"] = SCHEMA_EXAMPLE["activist_13d"].copy()
    if not isinstance(out["summary"], str):
        out["summary"] = ""
    return out


class ResearchCache:
    """Per-(ticker, date) JSON cache so dev iteration is ~free."""

    def __init__(self, root: Path | str = CACHE_DIR):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _key(self, ticker: str, facts: dict) -> Path:
        stamp = date.today().isoformat().replace("-", "")
        # facts hash — so if price/sector change mid-day we still re-use
        h = hashlib.sha1(ticker.encode()).hexdigest()[:8]
        return self.root / f"{stamp}_{ticker.upper()}_{h}.json"

    def get(self, ticker: str, facts: dict) -> dict | None:
        p = self._key(ticker, facts)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except Exception:
            return None

    def put(self, ticker: str, facts: dict, data: dict) -> None:
        p = self._key(ticker, facts)
        p.write_text(json.dumps(data, indent=2, default=str))


def research_ticker_structured(
    client,
    ticker: str,
    facts: dict,
    model: str = "claude-haiku-4-5-20251001",
    cache: ResearchCache | None = None,
) -> dict:
    """
    Single Haiku call per ticker. Returns the normalized schema dict.
    On any parse/API failure, returns an empty schema — never raises.
    """
    cache = cache or ResearchCache()
    cached = cache.get(ticker, facts)
    if cached:
        return cached

    try:
        r = client.messages.create(
            model=model,
            max_tokens=900,
            tools=[{"type": "web_search_20250305", "name": "web_search"}],
            messages=[{"role": "user", "content": _prompt(ticker, facts)}],
        )
        text = " ".join(b.text for b in r.content if hasattr(b, "text")).strip()
    except Exception as e:
        text = ""
        parsed = {"_error": str(e)[:200]}
        out = _normalize(parsed)
        cache.put(ticker, facts, out)
        return out

    parsed = _extract_json(text)
    out = _normalize(parsed)
    out["_raw_len"] = len(text)
    cache.put(ticker, facts, out)
    return out


def score_structured(research: dict, cfg: dict) -> tuple[int, list[str]]:
    """
    Score typed fields only. Insider buying intentionally ignored here
    (owned by insider.py).
    """
    score = 0
    tags: list[str] = []

    act = research.get("activist_13d") or {}
    if act.get("present"):
        stake = act.get("stake_pct") or 0
        min_stake = cfg.get("activist", {}).get("min_stake_pct", 5.0)
        if stake >= min_stake:
            score += cfg.get("activist", {}).get("score", 4)
            tags.append("ACTIVIST_13D")

    cc = cfg.get("contracts", {})
    min_dollar = cc.get("min_dollar", 10_000_000)
    contracts = research.get("contracts") or []
    big_contracts = [c for c in contracts
                     if isinstance(c, dict)
                     and isinstance(c.get("dollar_value"), (int, float))
                     and c["dollar_value"] >= min_dollar]
    if big_contracts:
        score += cc.get("score", 3)
        tags.append("CONTRACT_CONFIRMED")

    aa = cfg.get("analyst_actions", {})
    actions = research.get("analyst_actions") or []
    upgrades = [a for a in actions if isinstance(a, dict)
                and a.get("direction") == "upgrade"]
    downgrades = [a for a in actions if isinstance(a, dict)
                  and a.get("direction") == "downgrade"]
    if upgrades:
        score += aa.get("upgrade_score", 2)
        tags.append("UPGRADE")
    if downgrades:
        score += aa.get("downgrade_score", -1)
        tags.append("DOWNGRADE")

    social = research.get("social") or {}
    if social.get("volume") in ("high", "extreme"):
        score += 2
        tags.append("SOCIAL_HYPE")
    if social.get("is_peak_hype"):
        score -= 1
        tags.append("PEAK_HYPE_RISK")

    return score, tags
