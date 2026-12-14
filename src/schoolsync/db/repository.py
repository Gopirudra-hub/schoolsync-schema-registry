from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from schoolsync.domain.models import CheckResult, ColumnSpec
from schoolsync.domain.versioning import classify_change, compute_schema_hash


def dataset_exists(conn: psycopg.Connection, tenant_id: str, dataset: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s LIMIT 1",
        (tenant_id, dataset),
    ).fetchone()
    return row is not None


def iter_raw_rows(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
    batch_size: int = 10_000,
) -> Iterator[tuple[str, int, dict[str, Any]]]:
    """Stream raw rows in ascending (source_file, source_row) order using a server-side cursor."""
    cursor_name = f"raw_stream_{uuid.uuid4().hex[:12]}"
    with conn.cursor(name=cursor_name) as cur:
        cur.itersize = batch_size
        cur.execute(
            """
            SELECT source_file, source_row, row_data
            FROM raw_records
            WHERE tenant_id = %s AND dataset = %s
            ORDER BY source_file, source_row
            """,
            (tenant_id, dataset),
        )
        for source_file, source_row, row_data in cur:
            yield source_file, source_row, row_data


def get_latest_version(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT tenant_id, dataset, version, columns_json, schema_hash,
                   change_type, suggestion_id, created_at
            FROM schema_versions
            WHERE tenant_id = %s AND dataset = %s
            ORDER BY version DESC
            LIMIT 1
            """,
            (tenant_id, dataset),
        )
        return cur.fetchone()


def list_versions(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT version, change_type, created_at
            FROM schema_versions
            WHERE tenant_id = %s AND dataset = %s
            ORDER BY version ASC
            """,
            (tenant_id, dataset),
        )
        return list(cur.fetchall())


def get_version(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
    version: int,
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT tenant_id, dataset, version, columns_json, schema_hash,
                   change_type, suggestion_id, created_at
            FROM schema_versions
            WHERE tenant_id = %s AND dataset = %s AND version = %s
            """,
            (tenant_id, dataset, version),
        )
        return cur.fetchone()


def get_suggestion(
    conn: psycopg.Connection,
    tenant_id: str,
    suggestion_id: str,
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT suggestion_id, tenant_id, dataset, columns_json, decision,
                   change_type, checks_json, version, approved_by, created_at, updated_at
            FROM suggestions
            WHERE tenant_id = %s AND suggestion_id = %s
            """,
            (tenant_id, suggestion_id),
        )
        return cur.fetchone()


def _lock_dataset_versions(conn: psycopg.Connection, tenant_id: str, dataset: str) -> None:
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))",
        (f"schoolsync:ver:{tenant_id}:{dataset}",),
    )


def save_new_suggestion(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
    columns: list[ColumnSpec],
    checks: list[CheckResult],
    decision_fn,
) -> dict[str, Any]:
    """Atomically classify change, persist suggestion, and create a version if approved."""
    suggestion_id = f"sug_{uuid.uuid4().hex[:16]}"
    cols_dicts = [c.to_dict() for c in columns]
    checks_dicts = [c.to_dict() for c in checks]
    schema_hash = compute_schema_hash(columns)

    with conn.transaction():
        _lock_dataset_versions(conn, tenant_id, dataset)
        latest = get_latest_version(conn, tenant_id, dataset)
        prev_specs = (
            [ColumnSpec.from_dict(c) for c in latest["columns_json"]]
            if latest is not None
            else None
        )
        change_type, change_needs_review = classify_change(prev_specs, columns)
        decision = decision_fn(checks, change_needs_review)

        saved_version: int | None = None
        create_new_version = False

        if decision == "approved":
            if latest is not None and latest["schema_hash"] == schema_hash:
                saved_version = latest["version"]
                change_type = None
            else:
                saved_version = (latest["version"] + 1) if latest is not None else 1
                create_new_version = True

        conn.execute(
            """
            INSERT INTO suggestions (
                suggestion_id, tenant_id, dataset, columns_json, decision,
                change_type, checks_json, version
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                suggestion_id,
                tenant_id,
                dataset,
                Jsonb(cols_dicts),
                decision,
                change_type,
                Jsonb(checks_dicts),
                saved_version,
            ),
        )

        if create_new_version:
            assert saved_version is not None and change_type is not None
            conn.execute(
                """
                INSERT INTO schema_versions (
                    tenant_id, dataset, version, columns_json, schema_hash,
                    change_type, suggestion_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tenant_id,
                    dataset,
                    saved_version,
                    Jsonb(cols_dicts),
                    schema_hash,
                    change_type,
                    suggestion_id,
                ),
            )

    return {
        "suggestion_id": suggestion_id,
        "dataset": dataset,
        "decision": decision,
        "version": saved_version,
        "change_type": change_type,
        "checks": checks_dicts,
    }


def approve_existing_suggestion(
    conn: psycopg.Connection,
    tenant_id: str,
    suggestion_id: str,
    dataset: str,
    columns: list[ColumnSpec],
    checks: list[CheckResult],
    approved_by: str | None,
) -> dict[str, Any]:
    """Atomically mark suggestion approved and create (or reuse identical) version."""
    cols_dicts = [c.to_dict() for c in columns]
    checks_dicts = [c.to_dict() for c in checks]
    schema_hash = compute_schema_hash(columns)

    with conn.transaction():
        _lock_dataset_versions(conn, tenant_id, dataset)
        latest = get_latest_version(conn, tenant_id, dataset)
        prev_specs = (
            [ColumnSpec.from_dict(c) for c in latest["columns_json"]]
            if latest is not None
            else None
        )
        change_type, _ = classify_change(prev_specs, columns)

        if latest is not None and latest["schema_hash"] == schema_hash:
            saved_version = latest["version"]
            change_type = None
            create_new_version = False
        else:
            saved_version = (latest["version"] + 1) if latest is not None else 1
            create_new_version = True

        conn.execute(
            """
            UPDATE suggestions
            SET columns_json = %s,
                decision = 'approved',
                change_type = %s,
                checks_json = %s,
                version = %s,
                approved_by = %s,
                updated_at = now()
            WHERE tenant_id = %s AND suggestion_id = %s
            """,
            (
                Jsonb(cols_dicts),
                change_type,
                Jsonb(checks_dicts),
                saved_version,
                approved_by,
                tenant_id,
                suggestion_id,
            ),
        )

        if create_new_version:
            assert change_type is not None
            conn.execute(
                """
                INSERT INTO schema_versions (
                    tenant_id, dataset, version, columns_json, schema_hash,
                    change_type, suggestion_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tenant_id,
                    dataset,
                    saved_version,
                    Jsonb(cols_dicts),
                    schema_hash,
                    change_type,
                    suggestion_id,
                ),
            )

    return {
        "suggestion_id": suggestion_id,
        "dataset": dataset,
        "decision": "approved",
        "version": saved_version,
        "change_type": change_type,
        "checks": checks_dicts,
    }


def create_build_job(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
    version: int,
) -> str:
    job_id = f"job_{uuid.uuid4().hex[:16]}"
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO build_jobs (job_id, tenant_id, dataset, version, status)
            VALUES (%s, %s, %s, %s, 'queued')
            """,
            (job_id, tenant_id, dataset, version),
        )
    return job_id


def get_build_job(
    conn: psycopg.Connection,
    tenant_id: str,
    job_id: str,
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT job_id, dataset, version, status, rows_received,
                   rows_loaded, rows_rejected, error
            FROM build_jobs
            WHERE tenant_id = %s AND job_id = %s
            """,
            (tenant_id, job_id),
        )
        return cur.fetchone()


def get_clean_build(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
    version: int,
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT tenant_id, dataset, version, clean_table_name,
                   rejected_table_name, job_id, built_at
            FROM clean_table_builds
            WHERE tenant_id = %s AND dataset = %s AND version = %s
            """,
            (tenant_id, dataset, version),
        )
        return cur.fetchone()


def resolve_default_build(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
) -> dict[str, Any] | None:
    """Resolve the active version's build if activated, else the highest built version."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT b.tenant_id, b.dataset, b.version, b.clean_table_name,
                   b.rejected_table_name, b.job_id, b.built_at
            FROM dataset_activations a
            JOIN clean_table_builds b
              ON b.tenant_id = a.tenant_id
             AND b.dataset = a.dataset
             AND b.version = a.active_version
            WHERE a.tenant_id = %s AND a.dataset = %s
            """,
            (tenant_id, dataset),
        )
        active = cur.fetchone()
        if active is not None:
            return active

        cur.execute(
            """
            SELECT tenant_id, dataset, version, clean_table_name,
                   rejected_table_name, job_id, built_at
            FROM clean_table_builds
            WHERE tenant_id = %s AND dataset = %s
            ORDER BY version DESC
            LIMIT 1
            """,
            (tenant_id, dataset),
        )
        return cur.fetchone()
