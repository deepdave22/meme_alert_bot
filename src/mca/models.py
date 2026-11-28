"""Pydantic domain models shared across modules."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class TokenCreated(BaseModel):
    """A new pump.fun token. `ts` is our receive time (unix seconds, float)."""

    kind: Literal["created"] = "created"
    ts: float
    mint: str
    name: str = ""
    symbol: str = ""
    uri: str = ""
    creator: str = ""
    bonding_curve: str = ""
    signature: str = ""
    slot: int | None = None
    chain_ts: int | None = None
    initial_buy_tokens: float | None = None
    initial_buy_sol: float | None = None
    v_sol: float | None = None
    v_tokens: float | None = None
    source: str = ""


class Trade(BaseModel):
    """A bonding-curve trade. Amounts in whole tokens / SOL. Price is SOL per token after the trade."""

    kind: Literal["trade"] = "trade"
    ts: float
    mint: str
    signature: str
    slot: int | None = None
    chain_ts: int | None = None
    trader: str
    is_buy: bool
    sol_amount: float
    token_amount: float
    sol_estimated: bool = False
    v_sol: float
    v_tokens: float
    r_tokens: float | None = None
    price_sol: float
    fee_bps: int | None = None
    creator: str | None = None
    quote_non_sol: bool = False  # curve quoted in another token (virtual SOL reserves == 0); not priced
    source: str = ""


class Migrated(BaseModel):
    """Bonding curve completed / token migrated to an AMM."""

    kind: Literal["migrated"] = "migrated"
    ts: float
    mint: str
    signature: str = ""
    pool: str = ""
    source: str = ""


class Tick(BaseModel):
    """Synthetic clock event so timers fire deterministically (live: wall clock; replay: event time)."""

    kind: Literal["tick"] = "tick"
    ts: float


Event = TokenCreated | Trade | Migrated | Tick


class TokenState(StrEnum):
    NEW = "NEW"
    OBSERVING = "OBSERVING"
    SCORED = "SCORED"
    ALERTED = "ALERTED"
    IGNORED = "IGNORED"
    REJECTED = "REJECTED"
    TRACKING_OUTCOME = "TRACKING_OUTCOME"
    CLOSED = "CLOSED"


class GateResult(BaseModel):
    """Outcome of a single safety gate. Every result is persisted, pass or fail."""

    gate: str
    passed: bool
    reason_code: str
    details: dict[str, Any] = Field(default_factory=dict)
    latency_ms: float = 0.0
    degraded: bool = False  # True if data was unavailable and the gate passed by default


class Confidence(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class Range(BaseModel):
    p10: float | None = None
    p50: float | None = None
    p90: float | None = None


class ScoreResult(BaseModel):
    """Output of the scoring layer (rules or ML)."""

    mode: Literal["RULES", "ML"] = "RULES"
    validated: bool = False
    opportunity_score: float
    rug_risk: float  # 0..100
    rug_reasons: list[str] = Field(default_factory=list)
    why: list[str] = Field(default_factory=list)
    upside: Range = Range()
    downside: Range = Range()
    p_tp_before_sl: float | None = None
    expected_net_pct: float | None = None
    confidence: Confidence = Confidence.LOW
    confidence_reason: str = ""
    similar_count: int | None = None
    similar_median_return: float | None = None
    similar_rug_rate: float | None = None
    should_alert: bool = False
