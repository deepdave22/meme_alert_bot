"""RugCheck free API client (cached, rate-limited, timeout-safe, degrades gracefully).

Verified 2026-11-28:
- `GET /v1/tokens/{id}/report/summary` and `/report` need no API key (swagger: no security block).
- `/report/summary` schema (dto.TokenCheckSummary): score, score_normalised, risks[{name,level,score,
  description,value}], lpLockedPct, tokenProgram, tokenType.
- `/report` has NO schema in swagger; fields used here were observed in live responses
  (tests/fixtures/rugcheck/report_*.json): rugged, risks, topHolders[{owner,pct,insider}], creator,
  creatorBalance, graphInsidersDetected, knownAccounts{addr:{type}}, totalHolders, token_extensions,
  transferFee. Treated as best-effort: any missing field => None.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from mca.config import RugcheckCfg
from mca.util.http import ResilientClient


@dataclass
class RugcheckReport:
    score_normalised: int | None
    rugged: bool | None
    risks: list[dict[str, Any]] = field(default_factory=list)
    graph_insiders: int | None = None
    total_holders: int | None = None
    top_holders: list[dict[str, Any]] = field(default_factory=list)
    known_accounts: dict[str, Any] = field(default_factory=dict)
    creator: str | None = None
    creator_balance: float | None = None
    source: str = "summary"

    def danger_risks(self, ignore: list[str]) -> list[dict[str, Any]]:
        return [r for r in self.risks if r.get("level") == "danger" and r.get("name") not in ignore]


def parse_report(body: dict[str, Any], full: bool) -> RugcheckReport:
    """Parse a /report or /report/summary JSON body."""
    return RugcheckReport(
        score_normalised=body.get("score_normalised"),
        rugged=body.get("rugged") if full else None,
        risks=list(body.get("risks") or []),
        graph_insiders=body.get("graphInsidersDetected") if full else None,
        total_holders=body.get("totalHolders") if full else None,
        top_holders=list(body.get("topHolders") or []) if full else [],
        known_accounts=dict(body.get("knownAccounts") or {}) if full else {},
        creator=body.get("creator") if full else None,
        creator_balance=body.get("creatorBalance") if full else None,
        source="report" if full else "summary",
    )


class RugcheckClient:
    """Cached client. `get()` returns None on any failure (callers flag degraded data)."""

    def __init__(self, cfg: RugcheckCfg, client: ResilientClient | None = None) -> None:
        self.cfg = cfg
        self.http = client or ResilientClient("rugcheck", cfg.timeout_s, cfg.min_interval_s, attempts=2)
        self._cache: dict[str, tuple[float, RugcheckReport]] = {}

    async def get(self, mint: str) -> RugcheckReport | None:
        hit = self._cache.get(mint)
        if hit and time.monotonic() - hit[0] < self.cfg.cache_ttl_s:
            return hit[1]
        path = "report" if self.cfg.use_full_report else "report/summary"
        try:
            body = await self.http.request_json("GET", f"{self.cfg.base_url}/v1/tokens/{mint}/{path}")
        except Exception:  # noqa: BLE001 - degrade gracefully
            return None
        if not isinstance(body, dict):
            return None
        rep = parse_report(body, self.cfg.use_full_report)
        self._cache[mint] = (time.monotonic(), rep)
        return rep

    async def aclose(self) -> None:
        await self.http.aclose()
