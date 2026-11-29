"""Configuration: secrets from env (.env) and tunables from config.yaml, both validated by pydantic."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Secrets(BaseSettings):
    """Secrets: only ever read from environment / .env. Never logged."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    solana_rpc_http_url: SecretStr | None = None  # optional (e.g. free Helius key URL); overrides config
    solana_rpc_ws_url: SecretStr | None = None
    mca_config: str = "config.yaml"


class IngestCfg(BaseModel):
    pumpportal_url: str = "wss://pumpportal.fun/api/data"
    pumpportal_enabled: bool = True
    solana_ws_url: str = "wss://api.mainnet-beta.solana.com"
    solana_logs_enabled: bool = True
    commitment: str = "confirmed"
    queue_maxsize: int = 20000
    dedupe_cache_size: int = 200000
    reconnect_base_s: float = 1.0
    reconnect_max_s: float = 60.0
    idle_timeout_s: float = 60
    tick_interval_s: float = 1.0


class TrackingCfg(BaseModel):
    max_tracked_mints: int = 300
    max_track_minutes: float = 60
    dead_after_minutes: float = 10
    snapshot_5s_until_s: int = 900
    snapshot_30s_until_s: int = 3600
    restart_gap_s: float = 20.0  # global trade-stream silence that marks process downtime (recovery)


class StorageCfg(BaseModel):
    db_path: str = "data/mca.sqlite3"
    retention_days_unlabeled_trades: int = 14
    record_raw_events: bool = True
    raw_dir: str = "data/raw"


class RpcCfg(BaseModel):
    http_url: str = "https://api.mainnet-beta.solana.com"
    timeout_s: float = 8
    max_rps: float = 4
    breaker_fail_threshold: int = 5
    breaker_reset_s: float = 60


class RugcheckCfg(BaseModel):
    enabled: bool = True
    base_url: str = "https://api.rugcheck.xyz"
    timeout_s: float = 6
    min_interval_s: float = 1.2
    cache_ttl_s: float = 600
    use_full_report: bool = True


class AuthorityGateCfg(BaseModel):
    enabled: bool = True
    risky_extensions: list[str] = Field(
        default_factory=lambda: [
            "transferFeeConfig",
            "permanentDelegate",
            "transferHook",
            "pausableConfig",
            "nonTransferable",
            "defaultAccountState",
            "confidentialTransferMint",
        ]
    )


class SellabilityGateCfg(BaseModel):
    enabled: bool = True
    require_observed_sell: bool = False


class RugcheckGateCfg(BaseModel):
    enabled: bool = True
    reject_if_rugged: bool = True
    max_danger_risks: int = 2
    ignore_risk_names: list[str] = Field(default_factory=list)


class HoldersGateCfg(BaseModel):
    enabled: bool = True
    max_top10_pct: float = 45.0
    max_creator_pct: float = 10.0


class CreatorGateCfg(BaseModel):
    enabled: bool = True
    max_prior_rugs: int = 2
    min_prior_launches_for_rate: int = 3
    max_rug_rate: float = 0.7


class ClustersGateCfg(BaseModel):
    enabled: bool = True
    funding_check_enabled: bool = False
    early_slots: int = 2
    max_insider_supply_pct: float = 30.0


class WashGateCfg(BaseModel):
    enabled: bool = True
    round_trip_tolerance: float = 0.05
    max_round_trip_wallets: int = 5
    min_volume_per_wallet_sol: float = 0.0


class MetadataGateCfg(BaseModel):
    enabled: bool = True
    hard_gate: bool = False
    timeout_s: float = 4
    duplicate_name_window_h: float = 24
    max_duplicate_names: int = 25
    # ipfs.io / dweb.link / w3s.link returned HTTP 429 "service worker gateway only" (verified 2026-11-28)
    ipfs_gateways: list[str] = Field(default_factory=lambda: [
        "https://pump.mypinata.cloud/ipfs", "https://gateway.pinata.cloud/ipfs", "https://4everland.io/ipfs"])


class CurveGateCfg(BaseModel):
    """Bonding-curve sanity. Standard pump.fun curves start at 30 virtual SOL and can never drop below it."""

    enabled: bool = True
    reject_mayhem: bool = True
    # Official Mayhem Mode trading agent (pump.fun/docs/mayhem-mode): fee-free, pump-funded AI trader.
    mayhem_agent_wallets: list[str] = Field(
        default_factory=lambda: ["BwWK17cbHxwWBKZkUYvzxLcNQ1YVyaFezduWbtm2de6s"])
    min_v_sol: float = 29.5


class GatesCfg(BaseModel):
    curve: CurveGateCfg = CurveGateCfg()
    authority: AuthorityGateCfg = AuthorityGateCfg()
    sellability: SellabilityGateCfg = SellabilityGateCfg()
    rugcheck: RugcheckGateCfg = RugcheckGateCfg()
    holders: HoldersGateCfg = HoldersGateCfg()
    creator: CreatorGateCfg = CreatorGateCfg()
    clusters: ClustersGateCfg = ClustersGateCfg()
    wash: WashGateCfg = WashGateCfg()
    metadata: MetadataGateCfg = MetadataGateCfg()


class DecisionCfg(BaseModel):
    snapshots_s: list[int] = Field(default_factory=lambda: [15, 30, 60, 120])
    decision_snapshots_s: list[int] = Field(default_factory=lambda: [30, 60, 120])
    gate_budget_ms: float = 3000


class RulesCfg(BaseModel):
    alert_min_opportunity: float = 60
    alert_max_rug_risk: float = 50
    opportunity_weights: dict[str, float] = Field(default_factory=dict)
    opportunity_norms: dict[str, float] = Field(default_factory=dict)
    rug_weights: dict[str, float] = Field(default_factory=dict)
    rug_norms: dict[str, float] = Field(default_factory=dict)


class LabelsCfg(BaseModel):
    horizons_min: list[int] = Field(default_factory=lambda: [5, 15, 30])
    rug_drop_from_peak: float = 0.80
    rug_insider_sell_pct: float = 0.50
    rug_insider_price_drop: float = 0.50
    tp_sl_pairs: list[tuple[float, float]] = Field(default_factory=lambda: [(0.30, 0.20)])


class PaperCfg(BaseModel):
    enabled: bool = True
    size_sol: float = 0.5
    entry_delay_s: float = 10
    take_profit: float = 0.30
    stop_loss: float = 0.20
    time_stop_min: float = 10
    fee_bps_per_side: float = 125
    priority_fee_sol: float = 0.0005
    extra_slippage_bps: float = 100
    india_tax_view: bool = False


class AlertsCfg(BaseModel):
    max_per_hour: int = 6
    heartbeat_minutes: float = 10
    followup_minutes: list[int] = Field(default_factory=lambda: [5, 15])
    dry_run_outbox: str = "data/outbox.jsonl"
    sol_usd_fallback: float = 0.0
    sol_usd_fetch: bool = True


class ModelCfg(BaseModel):
    ml_alerts_enabled: bool = False
    artifacts_dir: str = "data/models"
    seed: int = 42
    quantiles: list[float] = Field(default_factory=lambda: [0.1, 0.5, 0.9])
    walk_forward_folds: int = 5
    embargo_minutes: float = 15
    bootstrap_samples: int = 1000
    knn_neighbors: int = 200
    knn_min_pool_factor: float = 2.0   # ranges only when the pool is >= factor * k (else "similar" = everyone)
    knn_reload_minutes: float = 10     # refresh kNN index + labeled count from the DB (event time)


class ConfidenceCfg(BaseModel):
    min_total_labeled_tokens: int = 20000
    min_neighbors: int = 100
    max_ece: float = 0.05
    min_bucket_samples: int = 300


class MetricsCfg(BaseModel):
    http_port: int = 9108
    summary_interval_s: float = 60


class AppConfig(BaseModel):
    """Root of config.yaml."""

    ingest: IngestCfg = IngestCfg()
    tracking: TrackingCfg = TrackingCfg()
    storage: StorageCfg = StorageCfg()
    rpc: RpcCfg = RpcCfg()
    rugcheck: RugcheckCfg = RugcheckCfg()
    gates: GatesCfg = GatesCfg()
    decision: DecisionCfg = DecisionCfg()
    rules_v0: RulesCfg = RulesCfg()
    labels: LabelsCfg = LabelsCfg()
    paper: PaperCfg = PaperCfg()
    alerts: AlertsCfg = AlertsCfg()
    model: ModelCfg = ModelCfg()
    confidence: ConfidenceCfg = ConfidenceCfg()
    metrics: MetricsCfg = MetricsCfg()

    def config_hash(self) -> str:
        """Stable short hash of the effective config (stored with model runs / backtests)."""
        blob = json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:12]


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load config.yaml (path, $MCA_CONFIG, or ./config.yaml). Missing file => defaults."""
    p = Path(path or Secrets().mca_config)
    data: dict[str, Any] = {}
    if p.exists():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return AppConfig.model_validate(data)


def set_by_path(cfg: AppConfig, dotted: str, raw: str) -> Any:
    """Set a config value by dotted path at runtime (used by /threshold). Returns the coerced value."""
    parts = dotted.split(".")
    obj: Any = cfg
    for p in parts[:-1]:
        obj = obj[p] if isinstance(obj, dict) else getattr(obj, p)
    leaf = parts[-1]
    current = obj[leaf] if isinstance(obj, dict) else getattr(obj, leaf)
    value: Any
    if isinstance(current, bool):
        value = raw.lower() in ("1", "true", "yes", "on")
    elif isinstance(current, int):
        value = int(raw)
    elif isinstance(current, float):
        value = float(raw)
    else:
        value = raw
    if isinstance(obj, dict):
        obj[leaf] = value
    else:
        setattr(obj, leaf, value)
    return value
