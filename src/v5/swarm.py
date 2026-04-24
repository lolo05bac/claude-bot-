"""
src/v5/swarm.py — Workstream D

11-agent swarm + CIO debate, but each agent sees a DIFFERENT data slice.
v4 fed all 11 agents the same truncated 800-char research + same fact
sheet, producing structurally correlated votes. v5 hands each agent the
data that matches its mandate — nothing else — so genuine disagreement
emerges.

Public API:
    AGENTS                      dict[name, {weight, system_prompt, packet_fn}]
    STANCE_MAP                  stance -> numeric
    build_agent_packet(name, ctx)     -> str (the user-turn content)
    run_swarm_v5(client, candidates, cfg, debate_top=10) -> list[dict]
    parse_json(raw)             loose JSON extractor (handles code fences)

`candidates` is a list of dicts: {ticker, data (yf facts), tags, insider,
catalysts, research_struct, score}. `run_swarm_v5` iterates, dispatches
11 tailored prompts per ticker, synthesizes weighted consensus, and
(for top `debate_top`) runs a CIO debate round.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


STANCE_MAP = {"Strong Buy": 2, "Buy": 1, "Hold": 0, "Sell": -1, "Strong Sell": -2}

SONNET = "claude-sonnet-4-6"


# ─────────────────────────────────────────────────────────────────────
# Packet builders — one per agent. Each returns a STRING fed as the
# user turn. NO agent sees the full context blob. The ordering is
# deliberate: what each agent NEEDS and nothing else.
# ─────────────────────────────────────────────────────────────────────


def _fmt_dollars(v: float | int | None) -> str:
    if v is None or v == "" or v == 0:
        return "n/a"
    v = float(v)
    if v >= 1e9:
        return f"${v/1e9:.2f}B"
    if v >= 1e6:
        return f"${v/1e6:.1f}M"
    if v >= 1e3:
        return f"${v/1e3:.0f}K"
    return f"${v:.0f}"


def _packet_smart_money(ctx: dict) -> str:
    """Smart Money Tracker — EDGAR insider detail + 13D only."""
    t = ctx["ticker"]
    ins = ctx.get("insider") or {}
    research = ctx.get("research_struct") or {}
    act = research.get("activist_13d") or {}

    if not ins and not act.get("present"):
        return f"{t}: NO insider buying in the EDGAR window, NO 13D on file.\nEvaluate neutrally — absence of signal is the signal here."

    lines = [f"{t}: insider-money evidence (from real SEC filings)."]
    if ins:
        lines.append(
            f"Aggregate insider buying (last 30d): {_fmt_dollars(ins.get('total_value'))} "
            f"across {ins.get('n_insiders', 0)} insider(s), {ins.get('n_transactions', 0)} transactions."
        )
        lines.append(
            f"Tier: {ins.get('signal', 'n/a')}. Max single purchase: {_fmt_dollars(ins.get('max_single'))}. "
            f"C-suite buying: {'YES' if ins.get('has_ceo_cfo') else 'no'}. "
            f"Share of $ that is pre-planned (10b5-1): {ins.get('planned_share', 0)*100:.0f}%."
        )
        for b in ins.get("top_buyers", [])[:3]:
            lines.append(
                f"  - {b.get('name', '')} ({b.get('title', '')}): {_fmt_dollars(b.get('total'))}"
                f"{' [10b5-1]' if b.get('is_10b5_1') else ''}"
            )
    if act.get("present"):
        lines.append(
            f"13D filing: filer={act.get('filer')}, stake={act.get('stake_pct')}%, "
            f"date={act.get('date')}"
        )
    return "\n".join(lines)


def _packet_catalyst(ctx: dict) -> str:
    """Catalyst Specialist — calendar + prior surprise only."""
    t = ctx["ticker"]
    cats = ctx.get("catalysts") or {}
    upcoming = cats.get("scheduled") or []
    window = cats.get("window") or {}
    lines = [f"{t}: forward catalyst calendar ONLY. Ignore valuation."]
    if window.get("next_earnings"):
        lines.append(
            f"Next earnings: {window['next_earnings']} "
            f"(in {window.get('days_until_earnings')} calendar days)."
        )
    else:
        lines.append("No confirmed next-earnings date from Yahoo.")
    sur = window.get("prior_surprise_pct")
    if sur is not None:
        lines.append(f"Prior-quarter EPS surprise: {sur:+.1f}%.")
    research_cats = (ctx.get("research_struct") or {}).get("upcoming_catalysts") or []
    if research_cats:
        lines.append("Web-researched upcoming events:")
        for c in research_cats[:6]:
            lines.append(f"  - {c.get('type')} on {c.get('date')} ({c.get('certainty')})")
    if len(lines) == 1:
        lines.append("No forward catalysts found. That alone is the answer.")
    return "\n".join(lines)


def _packet_value(ctx: dict) -> str:
    """Value Investor — fundamentals + FCF only. No insider. No research."""
    t = ctx["ticker"]
    d = ctx.get("data", {})
    return "\n".join([
        f"{t}: valuation-only packet.",
        f"Price ${d.get('price')} | Mkt cap {_fmt_dollars(d.get('market_cap'))}",
        f"P/E={d.get('pe')} FwdPE={d.get('fwd_pe')} P/S={d.get('ps')} PEG={d.get('peg')}",
        f"Rev TTM={_fmt_dollars(d.get('rev_ttm'))} RevGrowth={d.get('rev_growth')}%",
        f"Margins: Gross={d.get('gross_margin')}% Op={d.get('op_margin')}% Net={d.get('net_margin')}%",
        f"ROE={d.get('roe')}% D/E={d.get('de')} FCF={_fmt_dollars(d.get('fcf'))}",
    ])


def _packet_social(ctx: dict) -> str:
    """Social Sentiment — research.social JSON only."""
    t = ctx["ticker"]
    s = ((ctx.get("research_struct") or {}).get("social")) or {}
    return "\n".join([
        f"{t}: social-sentiment snapshot.",
        f"Platforms mentioned: {', '.join(s.get('platforms') or []) or 'none'}",
        f"Volume: {s.get('volume', 'low')} | Sentiment: {s.get('sentiment', 'neutral')} | Peak hype: {s.get('is_peak_hype', False)}",
    ])


def _packet_technical(ctx: dict) -> str:
    """Technical — price position, short, beta."""
    t = ctx["ticker"]
    d = ctx.get("data", {})
    return "\n".join([
        f"{t}: technical-only packet.",
        f"Price ${d.get('price')} | 52wHigh delta={d.get('pct_52h')}% 52wLow delta={d.get('pct_52l')}%",
        f"Short float={d.get('short_pct')}% | Beta={d.get('beta')}",
    ])


def _packet_contrarian(ctx: dict) -> str:
    """Contrarian — negated packet. Highlight bear facts ONLY."""
    t = ctx["ticker"]
    d = ctx.get("data", {})
    ins = ctx.get("insider") or {}
    sig = (ins.get("planned_share", 0) > 0.5) if ins else False
    margin_comp = (d.get("op_margin") or 0) < 0
    valuation_stretch = (d.get("fwd_pe") or 0) > 50
    near_high = (d.get("pct_52h") or 0) > -5
    lines = [f"{t}: WHAT COULD GO WRONG? — bear-case packet."]
    if sig:
        lines.append(f"Caution: most insider $ is pre-planned 10b5-1 ({ins.get('planned_share', 0)*100:.0f}%)")
    if margin_comp:
        lines.append(f"Operating margin is NEGATIVE ({d.get('op_margin')}%).")
    if valuation_stretch:
        lines.append(f"Forward P/E is stretched at {d.get('fwd_pe')}.")
    if near_high:
        lines.append(f"Price is near 52w high ({d.get('pct_52h')}% from high).")
    if (d.get("short_pct") or 0) > 20:
        lines.append(f"Short float is {d.get('short_pct')}%. Why are so many betting against it?")
    if len(lines) == 1:
        lines.append("No obvious bear flags in the data — dig deeper.")
    return "\n".join(lines)


def _packet_macro(ctx: dict) -> str:
    """Macro — sector/industry only."""
    t = ctx["ticker"]
    d = ctx.get("data", {})
    return (f"{t}: sector={d.get('sector') or 'n/a'} | industry={d.get('industry') or 'n/a'}. "
            f"Evaluate the sector thesis ONLY. Is the wind at its back?")


def _packet_supply_chain(ctx: dict) -> str:
    """Supply Chain — industry + brief summary."""
    t = ctx["ticker"]
    d = ctx.get("data", {})
    summary = (ctx.get("research_struct") or {}).get("summary", "")
    return "\n".join([
        f"{t}: supply-chain lens. industry={d.get('industry') or 'n/a'}.",
        f"Summary from research: {summary[:400]}",
        "Is this company a chokepoint? What is customer concentration risk?",
    ])


def _packet_risk(ctx: dict, other_verdicts: list[dict] | None = None) -> str:
    """Risk Manager — aggregate + vote variance if available."""
    t = ctx["ticker"]
    d = ctx.get("data", {})
    base = [
        f"{t}: risk-sizing packet.",
        f"Price ${d.get('price')} | Beta={d.get('beta')} | Short={d.get('short_pct')}%",
        f"Op margin={d.get('op_margin')}% | D/E={d.get('de')}",
    ]
    if other_verdicts:
        stances = [STANCE_MAP.get(v.get("stance", "Hold"), 0) for v in other_verdicts]
        mean = sum(stances) / len(stances) if stances else 0
        var = sum((s - mean) ** 2 for s in stances) / len(stances) if stances else 0
        base.append(f"Other 10 agents' stance mean={mean:.2f} variance={var:.2f} "
                    f"(high variance = higher uncertainty = smaller position).")
    return "\n".join(base)


def _packet_quant(ctx: dict) -> str:
    """Quant — numeric vector only."""
    d = ctx.get("data", {})
    ins = ctx.get("insider") or {}
    return json.dumps({
        "ticker": ctx["ticker"],
        "price": d.get("price"),
        "pe": d.get("pe"), "fwd_pe": d.get("fwd_pe"), "ps": d.get("ps"), "peg": d.get("peg"),
        "rev_growth": d.get("rev_growth"),
        "op_margin": d.get("op_margin"), "net_margin": d.get("net_margin"),
        "roe": d.get("roe"), "de": d.get("de"),
        "short_pct": d.get("short_pct"),
        "pct_52h": d.get("pct_52h"), "pct_52l": d.get("pct_52l"),
        "beta": d.get("beta"),
        "insider_total_usd": ins.get("total_value", 0),
        "insider_cluster": ins.get("n_insiders", 0) >= 2,
    }, indent=None)


def _packet_growth(ctx: dict) -> str:
    """Growth Hunter — revenue/op leverage only."""
    t = ctx["ticker"]
    d = ctx.get("data", {})
    return "\n".join([
        f"{t}: growth-only packet.",
        f"Rev growth QoQ: {d.get('rev_growth')}%",
        f"Rev TTM: {_fmt_dollars(d.get('rev_ttm'))}",
        f"Operating margin: {d.get('op_margin')}% (is operating leverage expanding?)",
        f"Net margin: {d.get('net_margin')}% vs operating margin — widening gap = scale effects.",
    ])


# ─────────────────────────────────────────────────────────────────────
# Agent registry. Weights come from signals.yaml, system prompts here.
# ─────────────────────────────────────────────────────────────────────

AGENTS: dict[str, dict[str, Any]] = {
    "smart_money": {
        "label": "Smart Money Tracker",
        "prompt": ("You are the Smart Money analyst. Insider buying (especially CEO/CFO "
                   "discretionary open-market purchases $500K+) is THE most important signal. "
                   "13D activist filings are second. You only make a Strong Buy call when the "
                   "filing record supports it. Absence of insider activity is a Hold, not a Buy."),
        "packet": _packet_smart_money,
    },
    "catalyst": {
        "label": "Catalyst Specialist",
        "prompt": ("You are the Catalyst Specialist. A cheap stock with no catalyst is a "
                   "VALUE TRAP. What scheduled event in the next 0-6 months forces a re-rating? "
                   "If there is none, your stance is Hold regardless of anything else."),
        "packet": _packet_catalyst,
    },
    "value": {
        "label": "Value Investor",
        "prompt": ("You are Benjamin Graham. Focus on margin of safety, PEG<1, FCF yield. "
                   "Objective cheapness only — no narratives. Pre-profit companies near an "
                   "inflection are acceptable if the valuation gap is large."),
        "packet": _packet_value,
    },
    "social": {
        "label": "Social Sentiment",
        "prompt": ("You are the retail-sentiment analyst. Early hype + fundamentals = buy. "
                   "Late/peak hype with no fundamentals = avoid. You catch momentum 1-2 weeks "
                   "before it peaks."),
        "packet": _packet_social,
    },
    "technical": {
        "label": "Technical Analyst",
        "prompt": ("You are a chart specialist. Support/resistance, 52w position, short "
                   "interest math, breakout quality. A great company at a bad entry is "
                   "still a bad trade."),
        "packet": _packet_technical,
    },
    "contrarian": {
        "label": "Contrarian",
        "prompt": ("You are Michael Burry. Default skeptical. Your only job is to find the "
                   "bear case. Accounting red flags, customer concentration, unsustainable "
                   "margins, insider selling — whatever could cause a 30% drawdown."),
        "packet": _packet_contrarian,
    },
    "macro": {
        "label": "Macro Strategist",
        "prompt": ("You are Stan Druckenmiller. Sector wave + rate cycle + geopolitics only. "
                   "Great company + bad macro = bad trade. You do NOT pick individual names; "
                   "you say whether the sector tide is rising or falling."),
        "packet": _packet_macro,
    },
    "supply_chain": {
        "label": "Supply Chain Analyst",
        "prompt": ("You analyze supply-chain position. Is this a chokepoint? Customer "
                   "concentration? Order backlog vs revenue? Capacity constraints that give "
                   "pricing power?"),
        "packet": _packet_supply_chain,
    },
    "risk": {
        "label": "Risk Manager",
        "prompt": ("You are the risk manager. Output is POSITION SIZE and stop-loss. "
                   "2% for speculative, 5% for high-conviction, 10% max for best setups. "
                   "Flag any position with >25% single-event drawdown risk."),
        "packet": _packet_risk,
    },
    "quant": {
        "label": "Quant Factor",
        "prompt": ("You are a Renaissance Tech quant. You see only a numeric vector. "
                   "Score factors: value (PEG/FCF yield), momentum (52w position), quality "
                   "(ROE/margin), short-squeeze math. No narrative."),
        "packet": _packet_quant,
    },
    "growth": {
        "label": "Growth Hunter",
        "prompt": ("You are Peter Lynch. Revenue ACCELERATION and operating leverage. "
                   "Pre-profit inflections where QoQ growth is compounding."),
        "packet": _packet_growth,
    },
}


AGENT_ORDER = list(AGENTS.keys())


JSON_SYS_SUFFIX = (
    '\nReturn JSON ONLY, no backticks: '
    '{"stance":"Strong Buy|Buy|Hold|Sell|Strong Sell",'
    '"conviction":<1-10>,"target":<price or null>,'
    '"thesis":"<2 sentences>","risk":"<1 sentence>",'
    '"position_size":"<2-10% of portfolio>"}'
)


def parse_json(raw: str) -> dict:
    raw = raw.replace("```json", "").replace("```JSON", "").replace("```", "").strip()
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        raw = m.group(0)
    return json.loads(raw)


def build_agent_packet(name: str, ctx: dict,
                       other_verdicts: list[dict] | None = None) -> str:
    """Dispatch to the right packet builder."""
    agent = AGENTS[name]
    fn = agent["packet"]
    if name == "risk":
        return fn(ctx, other_verdicts)
    return fn(ctx)


def _call_agent(client, name: str, ctx: dict,
                other_verdicts: list[dict] | None,
                dump_packets: Path | None) -> dict:
    spec = AGENTS[name]
    packet = build_agent_packet(name, ctx, other_verdicts)

    if dump_packets:
        dump_packets.mkdir(parents=True, exist_ok=True)
        (dump_packets / f"{ctx['ticker']}_{name}.txt").write_text(
            f"=== {spec['label']} ===\n\n{packet}"
        )

    try:
        r = client.messages.create(
            model=SONNET, max_tokens=260,
            system=spec["prompt"] + JSON_SYS_SUFFIX,
            messages=[{"role": "user", "content": packet}],
        )
        parsed = parse_json(r.content[0].text)
        if parsed.get("stance") not in STANCE_MAP:
            parsed["stance"] = "Hold"
        return {"agent": name, "label": spec["label"], **parsed}
    except Exception as e:
        return {"agent": name, "label": spec["label"],
                "stance": "Hold", "conviction": 5, "target": None,
                "thesis": f"[error: {str(e)[:60]}]", "risk": "error",
                "position_size": "0%"}


def _consensus(verdicts: list[dict], weights: dict[str, float]) -> dict:
    tw = sum(weights.get(v["agent"], 0.0) for v in verdicts)
    if tw == 0:
        tw = 1.0
    ws = sum(STANCE_MAP.get(v["stance"], 0) * weights.get(v["agent"], 0.0) for v in verdicts) / tw
    ac = sum((v.get("conviction") or 5) * weights.get(v["agent"], 0.0) for v in verdicts) / tw
    targets = [v["target"] for v in verdicts
               if isinstance(v.get("target"), (int, float)) and v["target"] > 0]
    at = sum(targets) / len(targets) if targets else None
    stances = [STANCE_MAP.get(v["stance"], 0) for v in verdicts]
    mean = sum(stances) / len(stances)
    var = sum((s - mean) ** 2 for s in stances) / len(stances)
    dis = min(var ** 0.5 / 2.0, 1.0)

    if ws >= 1.3:
        con = "Strong Buy"
    elif ws >= 0.5:
        con = "Buy"
    elif ws >= -0.5:
        con = "Hold"
    elif ws >= -1.3:
        con = "Sell"
    else:
        con = "Strong Sell"

    return {"consensus": con, "weighted_stance": round(ws, 2),
            "conviction": round(ac, 1), "disagreement": round(dis, 2),
            "target": round(at, 2) if at else None}


def _run_debate(client, ctx: dict, verdicts: list[dict]) -> dict:
    t = ctx["ticker"]
    summary = "\n".join(
        f"- {AGENTS[v['agent']]['label']}: {v['stance']} "
        f"({v.get('conviction', 5)}/10) — {v.get('thesis', '')}"
        for v in verdicts if v["agent"] in AGENTS
    )
    try:
        r = client.messages.create(
            model=SONNET, max_tokens=350,
            system=("You are the CIO moderating an 11-analyst debate. Each analyst saw a "
                    "DIFFERENT data slice — their disagreement is meaningful, not noise. "
                    "Identify the key factual dispute, pick the evidence-heavier side, "
                    "and output a final verdict. "),
            messages=[{"role": "user", "content":
                       f"Stock: {t} at ${ctx.get('data', {}).get('price')}\n\n"
                       f"Agent verdicts:\n{summary}\n\n"
                       'Return JSON ONLY: {"final_stance":"Strong Buy|Buy|Hold|Sell|Strong Sell",'
                       '"conviction":<1-10>,"key_disagreement":"<what bulls vs bears disagree on>",'
                       '"evidence_winner":"bulls|bears",'
                       '"resolution":"<what fact would resolve it>",'
                       '"synthesis":"<3 sentence final verdict>"}'}],
        )
        return parse_json(r.content[0].text)
    except Exception as e:
        return {"final_stance": "Hold", "conviction": 5, "synthesis": f"[debate error: {str(e)[:60]}]"}


def run_swarm_v5(
    client,
    candidates: list[dict],
    cfg: dict,
    debate_top: int = 10,
    dump_packets_dir: Path | None = None,
) -> list[dict]:
    """
    For each candidate run 11 tailored agents + optional CIO debate.
    Returns enriched list sorted by weighted_stance desc.
    """
    weights = (cfg.get("swarm", {}) or {}).get("weights", {}) or {}
    results: list[dict] = []

    for i, c in enumerate(candidates):
        t = c["ticker"]
        ctx = {
            "ticker": t,
            "data": c.get("data", {}),
            "tags": c.get("tags", []),
            "insider": c.get("insider"),
            "catalysts": c.get("catalysts"),
            "research_struct": c.get("research_struct"),
            "score": c.get("score", 0),
        }
        print(f"  {t:6s}:", end="", flush=True)

        # Round 1: run all agents EXCEPT risk (risk sees the others' variance)
        verdicts: list[dict] = []
        for name in AGENT_ORDER:
            if name == "risk":
                continue
            v = _call_agent(client, name, ctx, None, dump_packets_dir)
            verdicts.append(v)
            ch = {"Strong Buy": "+", "Buy": "+", "Hold": "=",
                  "Sell": "-", "Strong Sell": "-"}.get(v["stance"], "?")
            print(ch, end="", flush=True)

        # Risk manager last — sees other votes
        risk_v = _call_agent(client, "risk", ctx, verdicts, dump_packets_dir)
        verdicts.append(risk_v)
        print(".", end="", flush=True)

        # Debate (top N only)
        debate_synthesis = ""
        if i < debate_top:
            dbt = _run_debate(client, ctx, verdicts)
            debate_synthesis = dbt.get("synthesis", "")
            stance = dbt.get("final_stance")
            if stance in STANCE_MAP:
                # CIO as a synthetic "agent" with its own weight (15%)
                verdicts.append({"agent": "cio", "label": "CIO (Debate)",
                                 "stance": stance, "conviction": dbt.get("conviction", 5),
                                 "target": None,
                                 "thesis": debate_synthesis, "risk": dbt.get("key_disagreement", "")})
                weights = {**weights, "cio": 0.15}
                print("D", end="", flush=True)
            else:
                print("d", end="", flush=True)

        cons = _consensus(verdicts, weights)
        upside = (f"{((cons['target']/ctx['data']['price'])-1)*100:+.0f}%"
                  if cons["target"] and ctx["data"].get("price") else "n/a")
        row = {
            "ticker": t,
            "price": ctx["data"].get("price"),
            "market_cap": ctx["data"].get("market_cap", 0),
            **cons,
            "upside": upside,
            "agents": verdicts,
            "tags": c.get("tags", []),
            "research_struct": c.get("research_struct"),
            "insider": c.get("insider"),
            "catalysts": c.get("catalysts"),
            "debate": debate_synthesis,
            "data": ctx["data"],
        }
        results.append(row)

        emoji = {"Strong Buy": "🟢", "Buy": "🟡", "Hold": "⚪",
                 "Sell": "🟠", "Strong Sell": "🔴"}.get(cons["consensus"], "?")
        print(f" {emoji} {cons['consensus']:12s} conv={cons['conviction']} "
              f"tgt=${cons['target'] or 0} ({upside})")

    results.sort(key=lambda x: x["weighted_stance"], reverse=True)
    return results
