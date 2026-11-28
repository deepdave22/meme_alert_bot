"""Shared helpers for scripts (config + repo bootstrap)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mca.config import AppConfig, load_config  # noqa: E402
from mca.db.repo import Repo  # noqa: E402


async def open_repo(db: str | None = None, cfg: AppConfig | None = None) -> tuple[AppConfig, Repo]:
    cfg = cfg or load_config(ROOT / "config.yaml")
    repo = Repo.for_path(db or str(ROOT / cfg.storage.db_path))
    await repo.init()
    return cfg, repo
