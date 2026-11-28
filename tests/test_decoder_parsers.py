"""Decoder + parser tests on REAL recorded payloads."""

from __future__ import annotations

from conftest import load_jsonl

from mca.ingest import pump_decoder as pd
from mca.ingest.pumpportal import parse_pumpportal
from mca.ingest.solana_logs import parse_logs_notification
from mca.models import Migrated, TokenCreated, Trade


def _all_events() -> list[object]:
    out: list[object] = []
    for m in load_jsonl("solana_logs/logs_sample.jsonl"):
        out.extend(parse_logs_notification(m, 1.0))
    return out


def test_trade_event_matches_onchain_crosscheck() -> None:
    """Sig 4LFDjD... was cross-checked against getTransaction: token delta -1056082200155 (a sell)."""
    for m in load_jsonl("solana_logs/logs_sample.jsonl"):
        v = m["params"]["result"]["value"]
        if v["signature"].startswith("4LFDjDds9mQd"):
            evs = parse_logs_notification(m, 1.0)
            t = next(e for e in evs if isinstance(e, Trade))
            assert t.is_buy is False
            assert round(t.token_amount * 10**6) == 1056082200155
            assert abs(t.sol_amount - 0.006764174) < 1e-12
            assert t.mint.endswith("pump")
            return
    raise AssertionError("cross-checked trade not in fixture")


def test_parse_sample_yields_trades_and_creates() -> None:
    evs = _all_events()
    trades = [e for e in evs if isinstance(e, Trade)]
    creates = [e for e in evs if isinstance(e, TokenCreated)]
    assert len(trades) > 300
    assert len(creates) == 2
    assert {c.symbol for c in creates} >= {"twin"}
    non_sol = {t.mint for t in trades if t.quote_non_sol}
    assert 0 < len(non_sol) < len({t.mint for t in trades})  # 6 of 44 mints in this sample
    for t in trades:
        if t.quote_non_sol:
            assert t.price_sol == 0 and t.v_sol == 0
            continue
        assert t.price_sol > 0 and t.v_tokens > 0
        if t.sol_estimated:
            assert abs(t.sol_amount - t.token_amount * t.price_sol) < 1e-9
    # observed fee config: 95 + 30 bps (or 0 on some events)
    assert any(t.fee_bps == 125 for t in trades)


def test_failed_transactions_are_skipped() -> None:
    for m in load_jsonl("solana_logs/logs_sample.jsonl"):
        if m["params"]["result"]["value"]["err"] is not None:
            assert parse_logs_notification(m, 1.0) == []


def test_bonding_curve_layout_and_progress() -> None:
    # real account bytes captured 2026-11-28 for curve HYG4oX... (creator DeknzV..., PumpPortal create fixture)
    import base64

    raw = base64.b64decode(
        "F7f4N2DYrGCCN6oMUW8CAHbzk+8KAAAAgp+XwL9wAQB2R3DzAwAAAACAxqR+jQMAALv4P/md0YTSijiKCGq2RlKkpumlLUfJOO6VnBMIIm8J"
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADmwg4AAAAAAD1fFwAAAAAAAACsI/wGAAAAAAAAAAAAAAAAAAAA"
        "AAAAAOMXThwAAAAAu/g/+Z3RhNKKOIoIarZGUqSm6aUtR8k47pWcEwgibwk=")
    st = pd.decode_bonding_curve(raw)
    assert st.creator == "DeknzVnAfvN2aJWBHqH5qMFLoFGtsGyPxfSdxYwr3j8k"
    assert st.token_total_supply == 10**15 and not st.complete
    assert st.virtual_sol_reserves - st.real_sol_reserves == 30 * 10**9  # 30 SOL virtual offset
    assert 0 < pd.curve_progress_pct(st.real_token_reserves) < 100


def test_pumpportal_create_and_ack() -> None:
    rows = load_jsonl("pumpportal/creates_and_acks.jsonl")
    evs = [e for r in rows for e in parse_pumpportal(r["raw"], r["recv_ts"])]
    creates = [e for e in evs if isinstance(e, TokenCreated)]
    assert len(creates) == 2
    c = creates[0]
    assert c.mint == "7vfRztkzFDndReXRSz4zSzKHppJD4ZfcPVMU5YMnpump"
    assert c.creator == "DeknzVnAfvN2aJWBHqH5qMFLoFGtsGyPxfSdxYwr3j8k"
    assert c.initial_buy_sol and c.initial_buy_sol > 0
    # acks and the "trades need a funded key" refusal yield nothing
    assert len(evs) == 2


def test_pumpportal_migrations() -> None:
    rows = load_jsonl("pumpportal/migrations_probe.jsonl")
    evs = [e for r in rows for e in parse_pumpportal(r["raw"], r["recv_ts"])]
    assert evs and all(isinstance(e, Migrated) for e in evs)
    assert {e.pool for e in evs if isinstance(e, Migrated)} >= {"pump-amm"}
