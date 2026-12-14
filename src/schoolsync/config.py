from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(REPO_ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    database_url: str
    tenants_file: Path
    build_workers: int = 4
    db_pool_min: int = 2
    db_pool_max: int = 16
    log_level: str = "INFO"


def load_settings() -> Settings:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable must be set.")
    tenants_path = Path(
        os.environ.get("TENANTS_FILE", str(REPO_ROOT / "seed" / "tenants.json"))
    )
    return Settings(
        database_url=database_url,
        tenants_file=tenants_path,
        build_workers=int(os.environ.get("BUILD_WORKERS", "4")),
        db_pool_min=int(os.environ.get("DB_POOL_MIN", "2")),
        db_pool_max=int(os.environ.get("DB_POOL_MAX", "16")),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
    )


def load_api_keys(tenants_file: Path) -> dict[str, str]:
    """Return mapping of api_key -> tenant_id from tenants.json."""
    raw = json.loads(tenants_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError(f"Expected JSON object in {tenants_file}")
    return {str(k): str(v) for k, v in raw.items()}
