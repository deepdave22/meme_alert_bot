"""Decoder for pump.fun Anchor events and the BondingCurve account.

Layouts were verified on 2026-11-28 against live mainnet data:
- TradeEvent `token_amount` matched getTransaction token-balance deltas exactly (3/3 samples).
- BondingCurve account fields matched PumpPortal's create payload (creator, 1B supply, 30 SOL virtual).
Only the stable *prefix* of each struct is decoded; trailing fields added by later program upgrades
are ignored so an upgrade that appends fields does not break parsing.
"""

from __future__ import annotations

import base64
import hashlib
import struct
from dataclasses import dataclass

import base58

PUMP_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
TOKEN_DECIMALS = 6
LAMPORTS_PER_SOL = 1_000_000_000
TOKEN_TOTAL_SUPPLY = 1_000_000_000  # whole tokens; verified from BondingCurve.token_total_supply
INITIAL_REAL_TOKEN_RESERVES = 793_100_000  # whole tokens; = 1073M virtual - 279.9M offset (verified)


def _disc(name: str) -> bytes:
    return hashlib.sha256(f"event:{name}".encode()).digest()[:8]


TRADE_EVENT_DISC = _disc("TradeEvent")
CREATE_EVENT_DISC = _disc("CreateEvent")
COMPLETE_EVENT_DISC = _disc("CompleteEvent")


@dataclass(frozen=True, slots=True)
class DecodedTrade:
    """Raw TradeEvent fields (integers in base units)."""

    mint: str
    sol_amount: int
    token_amount: int
    is_buy: bool
    user: str
    timestamp: int
    virtual_sol_reserves: int
    virtual_token_reserves: int
    real_sol_reserves: int
    real_token_reserves: int
    fee_basis_points: int | None
    creator: str | None
    creator_fee_basis_points: int | None


@dataclass(frozen=True, slots=True)
class DecodedCreate:
    """Raw CreateEvent prefix fields."""

    name: str
    symbol: str
    uri: str
    mint: str
    bonding_curve: str
    user: str
    creator: str | None
    timestamp: int | None


@dataclass(frozen=True, slots=True)
class DecodedComplete:
    """CompleteEvent: bonding curve finished (token graduates / migrates)."""

    user: str
    mint: str
    bonding_curve: str
    timestamp: int | None


@dataclass(frozen=True, slots=True)
class BondingCurveState:
    """BondingCurve account state (base units)."""

    virtual_token_reserves: int
    virtual_sol_reserves: int
    real_token_reserves: int
    real_sol_reserves: int
    token_total_supply: int
    complete: bool
    creator: str | None


def _pk(b: bytes, o: int) -> str:
    return base58.b58encode(b[o : o + 32]).decode()


def _string(b: bytes, o: int) -> tuple[str, int]:
    (n,) = struct.unpack_from("<I", b, o)
    o += 4
    if n > 1024 or o + n > len(b):
        raise ValueError("bad borsh string length")
    return b[o : o + n].decode("utf-8", errors="replace"), o + n


def decode_trade(b: bytes) -> DecodedTrade:
    """Decode a TradeEvent payload (including the 8-byte discriminator)."""
    if b[:8] != TRADE_EVENT_DISC or len(b) < 8 + 32 + 16 + 1 + 32 + 8 + 32:
        raise ValueError("not a TradeEvent")
    o = 8
    mint = _pk(b, o)
    o += 32
    sol, tok = struct.unpack_from("<QQ", b, o)
    o += 16
    is_buy = b[o] == 1
    o += 1
    user = _pk(b, o)
    o += 32
    ts, vsol, vtok, rsol, rtok = struct.unpack_from("<qQQQQ", b, o)
    o += 40
    fee_bps: int | None = None
    creator: str | None = None
    creator_fee_bps: int | None = None
    # fee_recipient(32) fee_basis_points(8) fee(8) creator(32) creator_fee_basis_points(8) creator_fee(8)
    if len(b) >= o + 32 + 16 + 32 + 16:
        o += 32
        (fee_bps,) = struct.unpack_from("<Q", b, o)
        o += 16
        creator = _pk(b, o)
        o += 32
        (creator_fee_bps,) = struct.unpack_from("<Q", b, o)
    return DecodedTrade(mint, sol, tok, is_buy, user, ts, vsol, vtok, rsol, rtok, fee_bps, creator, creator_fee_bps)


def decode_create(b: bytes) -> DecodedCreate:
    """Decode a CreateEvent payload prefix."""
    if b[:8] != CREATE_EVENT_DISC:
        raise ValueError("not a CreateEvent")
    o = 8
    name, o = _string(b, o)
    symbol, o = _string(b, o)
    uri, o = _string(b, o)
    mint = _pk(b, o)
    bonding_curve = _pk(b, o + 32)
    user = _pk(b, o + 64)
    o += 96
    creator = _pk(b, o) if len(b) >= o + 32 else None
    o += 32
    ts = struct.unpack_from("<q", b, o)[0] if len(b) >= o + 8 else None
    return DecodedCreate(name, symbol, uri, mint, bonding_curve, user, creator, ts)


def decode_complete(b: bytes) -> DecodedComplete:
    """Decode a CompleteEvent payload."""
    if b[:8] != COMPLETE_EVENT_DISC:
        raise ValueError("not a CompleteEvent")
    ts = struct.unpack_from("<q", b, 104)[0] if len(b) >= 112 else None
    return DecodedComplete(_pk(b, 8), _pk(b, 40), _pk(b, 72), ts)


def decode_bonding_curve(data: bytes) -> BondingCurveState:
    """Decode a BondingCurve account (raw account bytes)."""
    if len(data) < 49:
        raise ValueError("bonding curve account too short")
    vtok, vsol, rtok, rsol, supply = struct.unpack_from("<QQQQQ", data, 8)
    creator = _pk(data, 49) if len(data) >= 81 else None
    return BondingCurveState(vtok, vsol, rtok, rsol, supply, data[48] == 1, creator)


def iter_program_data(logs: list[str], program_id: str = PUMP_PROGRAM_ID) -> list[bytes]:
    """Return decoded `Program data:` payloads emitted while `program_id` is the innermost invoked program."""
    stack: list[str] = []
    out: list[bytes] = []
    for line in logs:
        if line.startswith("Program ") and " invoke [" in line:
            stack.append(line.split()[1])
        elif line.startswith("Program ") and (line.endswith(" success") or " failed" in line):
            if stack:
                stack.pop()
        elif line.startswith("Program data: ") and stack and stack[-1] == program_id:
            try:
                out.append(base64.b64decode(line[len("Program data: ") :]))
            except ValueError:
                continue
    return out


def price_sol_per_token(virtual_sol_reserves: int, virtual_token_reserves: int) -> float:
    """Spot price in SOL per whole token from virtual reserves."""
    if virtual_token_reserves <= 0:
        return 0.0
    return float((virtual_sol_reserves / LAMPORTS_PER_SOL) / (virtual_token_reserves / 10**TOKEN_DECIMALS))


def curve_progress_pct(real_token_reserves: int) -> float:
    """Bonding-curve progress 0..100 from remaining real token reserves."""
    remaining = real_token_reserves / 10**TOKEN_DECIMALS
    return float(max(0.0, min(100.0, (INITIAL_REAL_TOKEN_RESERVES - remaining) / INITIAL_REAL_TOKEN_RESERVES * 100)))
