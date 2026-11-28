"""SQLAlchemy Core schema. Portable to Postgres (only generic types used)."""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

SCHEMA_VERSION = 1
metadata = MetaData()

tokens = Table(
    "tokens",
    metadata,
    Column("mint", String, primary_key=True),
    Column("created_ts", Float, nullable=False),
    Column("name", String),
    Column("symbol", String),
    Column("uri", String),
    Column("creator", String),
    Column("bonding_curve", String),
    Column("signature", String),
    Column("slot", Integer),
    Column("initial_buy_sol", Float),
    Column("initial_buy_tokens", Float),
    Column("state", String, nullable=False),
    Column("state_ts", Float),
    Column("state_reason", String),
    Column("decision_ts", Float),
    Column("migrated_ts", Float),
    Column("closed_ts", Float),
    Column("source", String),
    Index("ix_tokens_created", "created_ts"),
    Index("ix_tokens_creator", "creator"),
)

trades = Table(
    "trades",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("mint", String, nullable=False),
    Column("ts", Float, nullable=False),
    Column("signature", String, nullable=False),
    Column("slot", Integer),
    Column("trader", String, nullable=False),
    Column("is_buy", Boolean, nullable=False),
    Column("sol_amount", Float, nullable=False),
    Column("token_amount", Float, nullable=False),
    Column("sol_estimated", Boolean, default=False),
    Column("price_sol", Float, nullable=False),
    Column("v_sol", Float),
    Column("v_tokens", Float),
    Column("r_tokens", Float),
    Column("fee_bps", Integer),
    UniqueConstraint("signature", "mint", "trader", "is_buy", "token_amount", name="uq_trade"),
    Index("ix_trades_mint_ts", "mint", "ts"),
)

price_snapshots = Table(
    "price_snapshots",
    metadata,
    Column("mint", String, primary_key=True),
    Column("offset_s", Integer, primary_key=True),
    Column("ts", Float, nullable=False),
    Column("price_sol", Float),
    Column("mcap_sol", Float),
    Column("curve_progress", Float),
    Column("cum_volume_sol", Float),
    Column("buys", Integer),
    Column("sells", Integer),
    Column("unique_buyers", Integer),
    Column("unique_sellers", Integer),
    Column("has_trade", Boolean),
    Index("ix_snap_ts", "ts"),
)

gate_results = Table(
    "gate_results",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("mint", String, nullable=False),
    Column("ts", Float, nullable=False),
    Column("offset_s", Integer),
    Column("gate", String, nullable=False),
    Column("passed", Boolean, nullable=False),
    Column("reason_code", String, nullable=False),
    Column("details", JSON),
    Column("latency_ms", Float),
    Column("degraded", Boolean, default=False),
    Index("ix_gates_mint", "mint"),
    Index("ix_gates_ts", "ts"),
)

feature_snapshots = Table(
    "feature_snapshots",
    metadata,
    Column("mint", String, primary_key=True),
    Column("offset_s", Integer, primary_key=True),
    Column("ts", Float, nullable=False),
    Column("features", JSON, nullable=False),
    Column("missing", JSON),
    Index("ix_feat_ts", "ts"),
)

decisions = Table(
    "decisions",
    metadata,
    Column("mint", String, primary_key=True),
    Column("offset_s", Integer, primary_key=True),
    Column("ts", Float, nullable=False),
    Column("mode", String),
    Column("opportunity", Float),
    Column("rug_risk", Float),
    Column("gates_passed", Boolean),
    Column("should_alert", Boolean),
    Column("alerted", Boolean),
    Column("suppressed_reason", String),
    Column("payload", JSON),
    Index("ix_dec_ts", "ts"),
)

labels = Table(
    "labels",
    metadata,
    Column("mint", String, primary_key=True),
    Column("entry_kind", String, primary_key=True),  # "snap30", "alert", ...
    Column("horizon_min", Integer, primary_key=True),
    Column("entry_ts", Float, nullable=False),
    Column("entry_price", Float, nullable=False),
    Column("max_return", Float),
    Column("max_drawdown", Float),
    Column("final_return", Float),
    Column("rugged", Boolean),
    Column("tp_sl", JSON),
    Column("complete", Boolean),
    Index("ix_labels_entry_ts", "entry_ts"),
)

alerts = Table(
    "alerts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("mint", String, nullable=False),
    Column("ts", Float, nullable=False),
    Column("offset_s", Integer),
    Column("mode", String),
    Column("opportunity", Float),
    Column("rug_risk", Float),
    Column("confidence", String),
    Column("entry_price", Float),
    Column("message", Text),
    Column("telegram_message_id", Integer),
    Column("payload", JSON),
    UniqueConstraint("mint", name="uq_alert_mint"),
    Index("ix_alerts_ts", "ts"),
)

feedback = Table(
    "feedback",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Float, nullable=False),
    Column("mint", String),
    Column("alert_id", Integer),
    Column("kind", String, nullable=False),  # good | bad | mute_creator
    Column("user_id", String),
)

paper_trades = Table(
    "paper_trades",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("alert_id", Integer),
    Column("mint", String, nullable=False),
    Column("signal_ts", Float, nullable=False),
    Column("entry_ts", Float),
    Column("entry_price", Float),
    Column("exit_ts", Float),
    Column("exit_price", Float),
    Column("exit_reason", String),
    Column("gross_return", Float),
    Column("net_return", Float),
    Column("net_sol", Float),
    Column("costs", JSON),
    Column("status", String, nullable=False),  # OPEN | CLOSED | NO_FILL
    Index("ix_paper_mint", "mint"),
)

model_runs = Table(
    "model_runs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Float, nullable=False),
    Column("version", String, nullable=False),
    Column("data_from", Float),
    Column("data_to", Float),
    Column("n_rows", Integer),
    Column("metrics", JSON),
    Column("config_hash", String),
    Column("seed", Integer),
    Column("validated", Boolean, nullable=False),
    Column("reason", Text),
    Column("artifact_path", String),
)

wallets = Table(
    "wallets",
    metadata,
    Column("address", String, primary_key=True),
    Column("kind", String),  # creator | trader
    Column("launches", Integer, default=0),
    Column("rugs", Integer, default=0),
    Column("avg_lifespan_min", Float),
    Column("updated_ts", Float),
    Column("notes", Text),
)

blocklist = Table(
    "blocklist",
    metadata,
    Column("address", String, primary_key=True),
    Column("reason", String),
    Column("ts", Float),
)

smart_wallets = Table(
    "smart_wallets",
    metadata,
    Column("address", String, primary_key=True),
    Column("source", String),  # feedback | historical | manual
    Column("ts", Float),
    Column("notes", Text),
)

kv = Table(
    "kv",
    metadata,
    Column("key", String, primary_key=True),
    Column("value", JSON),
)
