"""LightGBM models: quantile regressors (P10/P50/P90) for 15m max return and max drawdown, a calibrated rug
classifier, and an optional calibrated TP-before-SL classifier. Reproducible via seed.

ML-driven alerts stay disabled unless the latest walk-forward run passes the validation gate
(scoring/validate.py) AND model.ml_alerts_enabled is true.
"""

from __future__ import annotations

import pickle
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd

from mca.scoring.calibration import IsotonicCalibrator
from mca.scoring.dataset import NUMERIC_FEATURES

H = 15
TARGETS = {"max_return": f"max_return_{H}m", "max_drawdown": f"max_drawdown_{H}m"}


def _params(seed: int, objective: str, **kw: Any) -> dict[str, Any]:
    return {"objective": objective, "learning_rate": 0.05, "num_leaves": 15, "min_data_in_leaf": 30,
            "feature_fraction": 0.8, "bagging_fraction": 0.8, "bagging_freq": 1, "seed": seed,
            "deterministic": True, "force_col_wise": True, "verbose": -1, "num_threads": 1, **kw}


class ModelBundle:
    """All models + calibrators, saved as one pickle artifact."""

    def __init__(self, quantiles: list[float], seed: int) -> None:
        self.quantiles, self.seed = list(quantiles), seed
        self.q_models: dict[str, dict[float, lgb.Booster]] = {}
        self.rug: lgb.Booster | None = None
        self.rug_cal = IsotonicCalibrator()
        self.tp: lgb.Booster | None = None
        self.tp_cal = IsotonicCalibrator()
        self.features = list(NUMERIC_FEATURES)

    def _x(self, df: pd.DataFrame) -> pd.DataFrame:
        return df.reindex(columns=self.features).astype(float)

    def fit(self, df: pd.DataFrame, rounds: int = 200, calib_frac: float = 0.2) -> ModelBundle:
        """Fit on a time-sorted frame; the last `calib_frac` (by time) is held out to calibrate probabilities."""
        df = df.sort_values("ts", kind="mergesort").reset_index(drop=True)
        n_cal = max(int(len(df) * calib_frac), 1)
        fit_df, cal_df = df.iloc[:-n_cal], df.iloc[-n_cal:]
        if len(fit_df) < 20:
            fit_df, cal_df = df, df.iloc[0:0]
        x = self._x(fit_df)
        for name, col in TARGETS.items():
            self.q_models[name] = {}
            y = fit_df[col].astype(float)
            for q in self.quantiles:
                ds = lgb.Dataset(x, y, free_raw_data=False)
                self.q_models[name][q] = lgb.train(_params(self.seed, "quantile", alpha=q), ds, rounds)
        yr = fit_df[f"rugged_{H}m"].astype(float)
        if yr.nunique() > 1:
            self.rug = lgb.train(_params(self.seed, "binary"), lgb.Dataset(x, yr), rounds)
            if len(cal_df):
                self.rug_cal.fit(self.rug.predict(self._x(cal_df)), cal_df[f"rugged_{H}m"].to_numpy(float))
        tcol = f"tp_before_sl_{H}m"
        m = fit_df[tcol].notna()
        if m.sum() >= 30 and fit_df.loc[m, tcol].nunique() > 1:
            self.tp = lgb.train(_params(self.seed, "binary"), lgb.Dataset(x[m], fit_df.loc[m, tcol]), rounds)
            cm = cal_df[tcol].notna() if len(cal_df) else pd.Series(dtype=bool)
            if len(cal_df) and cm.sum() >= 20:
                self.tp_cal.fit(self.tp.predict(self._x(cal_df[cm])), cal_df.loc[cm, tcol].to_numpy(float))
        return self

    def predict_frame(self, df: pd.DataFrame) -> pd.DataFrame:
        x = self._x(df)
        out = pd.DataFrame(index=df.index)
        for name, models in self.q_models.items():
            preds = np.column_stack([models[q].predict(x) for q in self.quantiles])
            preds.sort(axis=1)  # enforce non-crossing quantiles
            for i, q in enumerate(self.quantiles):
                out[f"{name}_q{int(q * 100)}"] = preds[:, i]
        out["p_rug"] = self.rug_cal.transform(self.rug.predict(x)) if self.rug is not None else np.nan
        out["p_tp"] = self.tp_cal.transform(self.tp.predict(x)) if self.tp is not None else np.nan
        return out

    def predict(self, feats: dict[str, Any]) -> dict[str, Any]:
        row = pd.DataFrame([{k: feats.get(k) for k in self.features}])
        p = self.predict_frame(row).iloc[0]
        qs = [int(q * 100) for q in self.quantiles]
        def rng(name: str) -> dict[str, float]:
            return {"p10": float(p[f"{name}_q{qs[0]}"]), "p50": float(p[f"{name}_q{qs[1]}"]),
                    "p90": float(p[f"{name}_q{qs[-1]}"])}
        return {"max_return": rng("max_return"), "max_drawdown": rng("max_drawdown"),
                "p_rug": float(p["p_rug"]) if not np.isnan(p["p_rug"]) else 0.5,
                "p_tp": float(p["p_tp"]) if not np.isnan(p["p_tp"]) else None}

    def save(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump(self, f)

    @staticmethod
    def load(path: str) -> ModelBundle:
        with open(path, "rb") as f:
            obj = pickle.load(f)  # noqa: S301 - our own artifact
        if not isinstance(obj, ModelBundle):
            raise TypeError("not a ModelBundle")
        return obj
