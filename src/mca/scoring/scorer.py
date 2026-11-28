"""Scorer facade: rules v0 always; kNN similar launches when data exists; ML only if validated AND enabled."""

from __future__ import annotations

from typing import Any

from mca.config import AppConfig
from mca.db.repo import Repo
from mca.models import Range, ScoreResult
from mca.scoring.confidence import Evidence, compute_confidence
from mca.scoring.dataset import build_dataset
from mca.scoring.knn import KnnIndex
from mca.scoring.rules_v0 import score_rules
from mca.util.logging import get_logger

log = get_logger("scorer")


class Scorer:
    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.knn: KnnIndex | None = None
        self.model: Any = None  # mca.scoring.model.ModelBundle when validated
        self.model_run: dict[str, Any] | None = None
        self.total_labeled = 0

    async def load(self, repo: Repo) -> None:
        """Load the kNN index from past labeled data and, if allowed, the latest validated model."""
        df = await build_dataset(repo)
        if not df.empty and self.cfg.gates.curve.reject_mayhem:
            # Mayhem Mode coins follow non-standard curve dynamics: never "similar" to an alertable coin.
            mayhem = await repo.mints_traded_by(self.cfg.gates.curve.mayhem_agent_wallets)
            df = df[~df["mint"].isin(mayhem)]
        self.total_labeled = int(df["mint"].nunique()) if not df.empty else 0
        self.knn = KnnIndex(df) if not df.empty else None
        self.model_run = await repo.latest_model_run()
        if self.cfg.model.ml_alerts_enabled and self.model_run and self.model_run.get("validated"):
            try:
                from mca.scoring.model import ModelBundle

                self.model = ModelBundle.load(str(self.model_run["artifact_path"]))
            except Exception as e:  # noqa: BLE001
                log.warning("model_load_failed", error=type(e).__name__)
                self.model = None

    def validation_reason(self) -> str:
        if not self.model_run:
            return "no model trained yet"
        if not self.model_run.get("validated"):
            return str(self.model_run.get("reason") or "validation failed")
        if not self.cfg.model.ml_alerts_enabled:
            return "validated but ml_alerts_enabled=false"
        return ""

    async def score(self, feats: dict[str, Any], repo: Repo, ts: float) -> ScoreResult:
        res = score_rules(feats, self.cfg.rules_v0, gates_passed=True)
        k = self.cfg.model.knn_neighbors
        nb = self.knn.query(feats, k, ts, self.cfg.paper) if self.knn else None
        # If the pool is not much larger than k, the "neighbours" are just everyone => not similar, show n/a.
        if nb and nb.pool < self.cfg.model.knn_min_pool_factor * k:
            nb = None
        n_nb = nb.count if nb else 0
        if nb and n_nb:
            res.similar_count, res.similar_median_return, res.similar_rug_rate = n_nb, nb.median_final, nb.rug_rate
        if nb and n_nb >= self.cfg.confidence.min_neighbors:
            # Empirical ranges from similar past launches (data-backed, still rules mode).
            res.upside = Range(p10=nb.up_p10, p50=nb.up_p50, p90=nb.up_p90)
            res.downside = Range(p10=nb.dn_p10, p50=nb.dn_p50, p90=nb.dn_p90)
            res.p_tp_before_sl, res.expected_net_pct = nb.p_tp_before_sl, nb.expected_net
        ece = None
        if self.model is not None:
            pred = self.model.predict(feats)
            res.mode, res.validated = "ML", True
            res.upside = Range(**pred["max_return"])
            res.downside = Range(**pred["max_drawdown"])
            res.rug_risk = round(100 * pred["p_rug"], 1)
            if pred.get("p_tp") is not None:
                res.p_tp_before_sl = pred["p_tp"]
            ece = (self.model_run or {}).get("metrics", {}).get("rug_ece")
            res.should_alert = (res.opportunity_score >= self.cfg.rules_v0.alert_min_opportunity
                                and res.rug_risk <= self.cfg.rules_v0.alert_max_rug_risk
                                and (res.expected_net_pct or 0) > 0)
        bucket = None
        if self.model is not None:
            buckets = (self.model_run or {}).get("metrics", {}).get("score_buckets") or {}
            bucket = buckets.get(str(int(res.opportunity_score // 20) * 20))
        level, why = compute_confidence(Evidence(
            mode=res.mode, model_validated=res.validated, ece=ece, n_neighbors=n_nb,
            data_complete=bool(feats.get("data_complete")), total_labeled=self.total_labeled, bucket=bucket,
            validation_reason=self.validation_reason()), self.cfg.confidence)
        res.confidence, res.confidence_reason = level, why
        return res
