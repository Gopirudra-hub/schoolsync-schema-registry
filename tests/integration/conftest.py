from __future__ import annotations

import os
import uuid
from pathlib import Path

import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from schoolsync.config import REPO_ROOT, Settings
from schoolsync.main import create_app

load_dotenv(REPO_ROOT / ".env", override=False)

RAW_RECORDS_DDL = """
CREATE TABLE IF NOT EXISTS raw_records (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT        NOT NULL,
    dataset      TEXT        NOT NULL,
    source_file  TEXT        NOT NULL,
    source_row   INTEGER     NOT NULL,
    row_data     JSONB       NOT NULL,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS raw_records_tenant_dataset_idx
    ON raw_records (tenant_id, dataset, source_file, source_row);
"""


@pytest.fixture(scope="session")
def test_db_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(RAW_RECORDS_DDL)
    return url


@pytest.fixture(scope="session")
def client(test_db_url: str):
    settings = Settings(
        database_url=test_db_url,
        tenants_file=REPO_ROOT / "seed" / "tenants.json",
        build_workers=4,
        db_pool_min=2,
        db_pool_max=16,
        log_level="WARNING",
    )
    app = create_app(settings)
    with TestClient(app) as tc:
        yield tc


@pytest.fixture
def seed_rows(test_db_url: str):
    def _insert(tenant: str, rows: list[dict | tuple[str, int, dict]], prefix: str = "it") -> str:
        ds = f"it_{prefix}_{uuid.uuid4().hex[:10]}"
        records = []
        for idx, item in enumerate(rows, start=1):
            if isinstance(item, tuple):
                sf, sr, data = item
            else:
                sf, sr, data = "file_a.csv", idx, item
            records.append((tenant, ds, sf, sr, Jsonb(data)))
        with psycopg.connect(test_db_url, autocommit=True) as conn, conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
                VALUES (%s, %s, %s, %s, %s)
                """,
                records,
            )
        return ds

    return _insert


@pytest.fixture
def append_rows(test_db_url: str):
    def _append(tenant: str, ds: str, rows: list[tuple[str, int, dict]]) -> None:
        records = [(tenant, ds, sf, sr, Jsonb(data)) for sf, sr, data in rows]
        with psycopg.connect(test_db_url, autocommit=True) as conn, conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
                VALUES (%s, %s, %s, %s, %s)
                """,
                records,
            )

    return _append
