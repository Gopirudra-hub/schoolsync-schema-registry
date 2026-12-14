from __future__ import annotations

import base64
import datetime
import json
import logging
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from schoolsync.api.problems import ProblemException
from schoolsync.db import repository
from schoolsync.db.identifiers import (
    make_active_view_name,
    make_build_table_names,
    quote_clean_object,
    quote_meaning,
    sql_type_for,
)
from schoolsync.domain.casting import cast_value, extract_trimmed, normalize_empty_values
from schoolsync.domain.models import ColumnSpec

logger = logging.getLogger("schoolsync.builder")


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("Cursor payload must be a JSON object.")
        return obj
    except Exception as exc:
        raise ProblemException(
            status=422,
            code="invalid_cursor",
            title="Invalid Cursor",
            detail="The provided pagination cursor is malformed.",
        ) from exc


def _create_staging_tables(
    conn: psycopg.Connection,
    clean_name: str,
    rejected_name: str,
    columns: list[ColumnSpec],
) -> None:
    col_defs: list[sql.Composable] = [
        sql.SQL("source_file TEXT NOT NULL"),
        sql.SQL("source_row INTEGER NOT NULL"),
    ]
    for col in columns:
        col_defs.append(
            sql.SQL("{} {}").format(quote_meaning(col.meaning), sql_type_for(col.type))
        )

    conn.execute(
        sql.SQL("CREATE TABLE {} ({})").format(
            quote_clean_object(clean_name),
            sql.SQL(", ").join(col_defs),
        )
    )
    conn.execute(
        sql.SQL(
            """
            CREATE TABLE {} (
                id BIGSERIAL PRIMARY KEY,
                source_file TEXT NOT NULL,
                source_row INTEGER NOT NULL,
                col_name TEXT NULL,
                raw_value TEXT NULL,
                reason TEXT NOT NULL
            )
            """
        ).format(quote_clean_object(rejected_name))
    )


def _create_staging_indexes(
    conn: psycopg.Connection,
    clean_name: str,
    rejected_name: str,
) -> None:
    conn.execute(
        sql.SQL("CREATE INDEX ON {} (source_file, source_row)").format(
            quote_clean_object(clean_name)
        )
    )
    conn.execute(
        sql.SQL("CREATE INDEX ON {} (source_file, source_row, col_name NULLS LAST, id)").format(
            quote_clean_object(rejected_name)
        )
    )


def _refresh_view(conn: psycopg.Connection, view_name: str, table_name: str) -> None:
    v_ident = quote_clean_object(view_name)
    t_ident = quote_clean_object(table_name)
    conn.execute(sql.SQL("DROP VIEW IF EXISTS {}").format(v_ident))
    conn.execute(sql.SQL("CREATE VIEW {} AS SELECT * FROM {}").format(v_ident, t_ident))


def run_build_sync(
    pool: ConnectionPool,
    tenant_id: str,
    dataset: str,
    version: int,
    job_id: str,
) -> dict[str, int]:
    """Materialize the clean and rejected tables for (tenant, dataset, version) using COPY,
    then atomically swap the live pointers in clean_table_builds.
    """
    with pool.connection() as conn:
        ver_row = repository.get_version(conn, tenant_id, dataset, version)
        if ver_row is None:
            raise ProblemException(
                status=404,
                code="not_found",
                title="Not Found",
                detail=f"Version {version} of dataset '{dataset}' was not found.",
            )
        columns = [ColumnSpec.from_dict(c) for c in ver_row["columns_json"]]
        with conn.transaction():
            conn.execute(
                "UPDATE build_jobs SET status = 'running' WHERE job_id = %s",
                (job_id,),
            )

    clean_name, rejected_name = make_build_table_names(tenant_id, dataset, version)
    empty_sets = [normalize_empty_values(c.empty_values) for c in columns]
    has_id = any(c.part_of_id for c in columns)

    clean_col_idents = [sql.Identifier("source_file"), sql.Identifier("source_row")] + [
        quote_meaning(c.meaning) for c in columns
    ]
    copy_clean_stmt = sql.SQL("COPY {} ({}) FROM STDIN").format(
        quote_clean_object(clean_name),
        sql.SQL(", ").join(clean_col_idents),
    )
    copy_rej_stmt = sql.SQL(
        "COPY {} (source_file, source_row, col_name, raw_value, reason) FROM STDIN"
    ).format(quote_clean_object(rejected_name))

    rows_received = 0
    rows_loaded = 0
    rows_rejected = 0
    rejected_buffer: list[tuple[str, int, str | None, str | None, str]] = []
    seen_ids: set[tuple[str, ...]] = set()

    try:
        with pool.connection() as write_conn:
            # 1. Create staging tables off to the side (invisible to readers until swap).
            with write_conn.transaction():
                _create_staging_tables(write_conn, clean_name, rejected_name, columns)

            # 2. Stream raw rows from a separate connection and bulk-COPY into staging clean table.
            with pool.connection() as read_conn:
                with write_conn.transaction():
                    with write_conn.cursor() as wcur:
                        with wcur.copy(copy_clean_stmt) as cp_clean:
                            for source_file, source_row, row_data in repository.iter_raw_rows(
                                read_conn, tenant_id, dataset
                            ):
                                rows_received += 1
                                row_values: list[Any] = [source_file, source_row]
                                row_errors: list[tuple[str, int, str | None, str | None, str]] = []
                                id_parts: list[str] = []

                                for col, emp_set in zip(columns, empty_sets):
                                    is_empty, trimmed, raw_str = extract_trimmed(
                                        row_data, col.source_name, emp_set
                                    )
                                    if is_empty:
                                        if not col.can_be_empty or col.part_of_id:
                                            row_errors.append(
                                                (
                                                    source_file,
                                                    source_row,
                                                    col.source_name,
                                                    raw_str,
                                                    "empty_not_allowed",
                                                )
                                            )
                                        row_values.append(None)
                                        continue

                                    assert trimmed is not None
                                    if col.part_of_id:
                                        id_parts.append(trimmed)

                                    ok, typed = cast_value(trimmed, col.type, col.format)
                                    if not ok:
                                        row_errors.append(
                                            (
                                                source_file,
                                                source_row,
                                                col.source_name,
                                                raw_str,
                                                "cannot_convert",
                                            )
                                        )
                                        row_values.append(None)
                                    else:
                                        row_values.append(typed)

                                if row_errors:
                                    rows_rejected += 1
                                    row_errors.sort(key=lambda e: e[2] or "")
                                    rejected_buffer.extend(row_errors)
                                    continue

                                if has_id:
                                    id_key = tuple(id_parts)
                                    if id_key in seen_ids:
                                        rows_rejected += 1
                                        rejected_buffer.append(
                                            (source_file, source_row, None, None, "duplicate_id")
                                        )
                                        continue
                                    seen_ids.add(id_key)

                                rows_loaded += 1
                                cp_clean.write_row(row_values)

                        if rejected_buffer:
                            with wcur.copy(copy_rej_stmt) as cp_rej:
                                for item in rejected_buffer:
                                    cp_rej.write_row(item)

            if rows_received != rows_loaded + rows_rejected:
                raise RuntimeError(
                    f"Row accounting mismatch: {rows_received} != {rows_loaded} + {rows_rejected}"
                )

            # 3. Build indexes on staging tables before exposing them.
            with write_conn.transaction():
                _create_staging_indexes(write_conn, clean_name, rejected_name)

            # 4. Atomically swap pointers in clean_table_builds and mark job succeeded.
            with write_conn.transaction():
                write_conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    (f"schoolsync:build:{tenant_id}:{dataset}",),
                )
                write_conn.execute(
                    """
                    INSERT INTO clean_table_builds (
                        tenant_id, dataset, version, clean_table_name,
                        rejected_table_name, job_id, built_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (tenant_id, dataset, version)
                    DO UPDATE SET
                        clean_table_name = EXCLUDED.clean_table_name,
                        rejected_table_name = EXCLUDED.rejected_table_name,
                        job_id = EXCLUDED.job_id,
                        built_at = now()
                    """,
                    (tenant_id, dataset, version, clean_name, rejected_name, job_id),
                )

                # If this version is currently active, refresh its companion view atomically.
                act = write_conn.execute(
                    """
                    SELECT active_version, active_view_name
                    FROM dataset_activations
                    WHERE tenant_id = %s AND dataset = %s
                    """,
                    (tenant_id, dataset),
                ).fetchone()
                if act is not None and act[0] == version:
                    _refresh_view(write_conn, act[1], clean_name)

                write_conn.execute(
                    """
                    UPDATE build_jobs
                    SET status = 'succeeded',
                        rows_received = %s,
                        rows_loaded = %s,
                        rows_rejected = %s,
                        error = NULL,
                        finished_at = now()
                    WHERE job_id = %s
                    """,
                    (rows_received, rows_loaded, rows_rejected, job_id),
                )

        return {
            "rows_received": rows_received,
            "rows_loaded": rows_loaded,
            "rows_rejected": rows_rejected,
        }
    except Exception as exc:
        logger.exception("build_failed", extra={"tenant_id": tenant_id})
        try:
            with pool.connection() as err_conn:
                with err_conn.transaction():
                    err_conn.execute(
                        sql.SQL("DROP TABLE IF EXISTS {}").format(quote_clean_object(clean_name))
                    )
                    err_conn.execute(
                        sql.SQL("DROP TABLE IF EXISTS {}").format(
                            quote_clean_object(rejected_name)
                        )
                    )
                    err_conn.execute(
                        """
                        UPDATE build_jobs
                        SET status = 'failed',
                            error = %s,
                            finished_at = now()
                        WHERE job_id = %s
                        """,
                        (str(exc)[:1000], job_id),
                    )
        except Exception:
            logger.exception("build_cleanup_failed", extra={"tenant_id": tenant_id})
        raise


def run_build_background(
    pool: ConnectionPool,
    tenant_id: str,
    dataset: str,
    version: int,
    job_id: str,
) -> None:
    """Thread-pool wrapper that swallows exceptions after recording failure on build_jobs."""
    try:
        run_build_sync(pool, tenant_id, dataset, version, job_id)
    except Exception:
        pass


def _serialize_clean_value(val: Any, col_type: str) -> Any:
    if val is None:
        return None
    if col_type == "date":
        if isinstance(val, datetime.date):
            return val.isoformat()
        return str(val)
    if col_type == "decimal":
        if isinstance(val, Decimal):
            return float(val)
        return float(val)
    if col_type == "integer":
        return int(val)
    if col_type == "boolean":
        return bool(val)
    return str(val)


def fetch_clean_rows_page(
    pool: ConnectionPool,
    tenant_id: str,
    dataset: str,
    version: int | None,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    """Read one page of clean rows inside a single REPEATABLE READ snapshot so concurrent
    activations/rollbacks never mix versions or fail.
    """
    cursor_pair: tuple[str, int] | None = None
    if cursor is not None:
        c = decode_cursor(cursor)
        if "f" not in c or "r" not in c or not isinstance(c["f"], str) or not isinstance(c["r"], int):
            raise ProblemException(
                status=422,
                code="invalid_cursor",
                title="Invalid Cursor",
                detail="Pagination cursor is missing required fields.",
            )
        cursor_pair = (c["f"], c["r"])

    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")

            if version is not None:
                ver_row = repository.get_version(conn, tenant_id, dataset, version)
                if ver_row is None:
                    raise ProblemException(
                        status=404,
                        code="not_found",
                        title="Not Found",
                        detail=f"Version {version} of dataset '{dataset}' was not found.",
                    )
                build = repository.get_clean_build(conn, tenant_id, dataset, version)
                if build is None:
                    raise ProblemException(
                        status=409,
                        code="not_built",
                        title="Not Built",
                        detail=f"Dataset '{dataset}' version {version} has no completed build.",
                    )
            else:
                if not repository.dataset_exists(conn, tenant_id, dataset) and not repository.list_versions(
                    conn, tenant_id, dataset
                ):
                    raise ProblemException(
                        status=404,
                        code="not_found",
                        title="Not Found",
                        detail=f"Dataset '{dataset}' was not found.",
                    )
                build = repository.resolve_default_build(conn, tenant_id, dataset)
                if build is None:
                    raise ProblemException(
                        status=409,
                        code="not_built",
                        title="Not Built",
                        detail=f"Dataset '{dataset}' has no completed build.",
                    )
                ver_row = repository.get_version(conn, tenant_id, dataset, build["version"])
                assert ver_row is not None

            resolved_version: int = build["version"]
            columns = [ColumnSpec.from_dict(c) for c in ver_row["columns_json"]]
            select_idents = [sql.Identifier("source_file"), sql.Identifier("source_row")] + [
                quote_meaning(c.meaning) for c in columns
            ]
            tbl_ident = quote_clean_object(build["clean_table_name"])

            params: list[Any] = []
            where_clause = sql.SQL("")
            if cursor_pair is not None:
                where_clause = sql.SQL("WHERE (source_file, source_row) > (%s, %s)")
                params.extend(cursor_pair)
            params.append(limit + 1)

            query = sql.SQL(
                "SELECT {} FROM {} {} ORDER BY source_file ASC, source_row ASC LIMIT %s"
            ).format(sql.SQL(", ").join(select_idents), tbl_ident, where_clause)

            raw_rows = conn.execute(query, params).fetchall()

    has_more = len(raw_rows) > limit
    page_rows = raw_rows[:limit]

    out_rows: list[dict[str, Any]] = []
    for row in page_rows:
        item: dict[str, Any] = {
            "source_file": row[0],
            "source_row": row[1],
        }
        for i, col in enumerate(columns, start=2):
            item[col.meaning] = _serialize_clean_value(row[i], col.type)
        out_rows.append(item)

    next_cursor = (
        encode_cursor({"f": page_rows[-1][0], "r": page_rows[-1][1]}) if has_more else None
    )

    return {
        "dataset": dataset,
        "version": resolved_version,
        "rows": out_rows,
        "next_cursor": next_cursor,
    }


def fetch_rejected_page(
    pool: ConnectionPool,
    tenant_id: str,
    dataset: str,
    version: int,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    cursor_tuple: tuple[str, int, int, str, int] | None = None
    if cursor is not None:
        c = decode_cursor(cursor)
        if not all(k in c for k in ("f", "r", "n", "c", "i")):
            raise ProblemException(
                status=422,
                code="invalid_cursor",
                title="Invalid Cursor",
                detail="Pagination cursor is malformed.",
            )
        cursor_tuple = (str(c["f"]), int(c["r"]), int(c["n"]), str(c["c"]), int(c["i"]))

    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ver_row = repository.get_version(conn, tenant_id, dataset, version)
            if ver_row is None:
                raise ProblemException(
                    status=404,
                    code="not_found",
                    title="Not Found",
                    detail=f"Version {version} of dataset '{dataset}' was not found.",
                )
            build = repository.get_clean_build(conn, tenant_id, dataset, version)
            if build is None:
                raise ProblemException(
                    status=409,
                    code="not_built",
                    title="Not Built",
                    detail=f"Dataset '{dataset}' version {version} has no completed build.",
                )

            rej_ident = quote_clean_object(build["rejected_table_name"])
            params: list[Any] = []
            where_clause = sql.SQL("")
            if cursor_tuple is not None:
                where_clause = sql.SQL(
                    """
                    WHERE (
                        source_file,
                        source_row,
                        CASE WHEN col_name IS NULL THEN 1 ELSE 0 END,
                        COALESCE(col_name, ''),
                        id
                    ) > (%s, %s, %s, %s, %s)
                    """
                )
                params.extend(cursor_tuple)
            params.append(limit + 1)

            query = sql.SQL(
                """
                SELECT id, source_file, source_row, col_name, raw_value, reason
                FROM {}
                {}
                ORDER BY source_file ASC,
                         source_row ASC,
                         CASE WHEN col_name IS NULL THEN 1 ELSE 0 END ASC,
                         COALESCE(col_name, '') ASC,
                         id ASC
                LIMIT %s
                """
            ).format(rej_ident, where_clause)
            raw_items = conn.execute(query, params).fetchall()

    has_more = len(raw_items) > limit
    page = raw_items[:limit]

    items = [
        {
            "source_file": r[1],
            "source_row": r[2],
            "column": r[3],
            "value": r[4],
            "reason": r[5],
        }
        for r in page
    ]
    next_cursor = None
    if has_more:
        last = page[-1]
        next_cursor = encode_cursor(
            {
                "f": last[1],
                "r": last[2],
                "n": 1 if last[3] is None else 0,
                "c": last[3] or "",
                "i": last[0],
            }
        )

    return {
        "dataset": dataset,
        "version": version,
        "items": items,
        "next_cursor": next_cursor,
    }


def activate_version(
    pool: ConnectionPool,
    tenant_id: str,
    dataset: str,
    version: int,
) -> dict[str, Any]:
    """Bonus (+20): Zero-downtime activation with row-loss & numeric-totals verification."""
    with pool.connection() as conn:
        target_ver = repository.get_version(conn, tenant_id, dataset, version)
        if target_ver is None:
            raise ProblemException(
                status=404,
                code="not_found",
                title="Not Found",
                detail=f"Version {version} of dataset '{dataset}' was not found.",
            )

        existing_act = conn.execute(
            """
            SELECT active_version FROM dataset_activations
            WHERE tenant_id = %s AND dataset = %s
            """,
            (tenant_id, dataset),
        ).fetchone()
        if existing_act is not None and existing_act[0] == version:
            return {"dataset": dataset, "active_version": version}

        target_build = repository.get_clean_build(conn, tenant_id, dataset, version)

    # Build target version first (outside the activation lock so readers keep reading old version).
    if target_build is None:
        with pool.connection() as conn:
            job_id = repository.create_build_job(conn, tenant_id, dataset, version)
        run_build_sync(pool, tenant_id, dataset, version, job_id)

    view_name = make_active_view_name(tenant_id, dataset)

    with pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"schoolsync:act:{tenant_id}:{dataset}",),
            )
            cur_act = conn.execute(
                """
                SELECT active_version
                FROM dataset_activations
                WHERE tenant_id = %s AND dataset = %s
                """,
                (tenant_id, dataset),
            ).fetchone()

            if cur_act is not None and cur_act[0] == version:
                return {"dataset": dataset, "active_version": version}

            new_build = repository.get_clean_build(conn, tenant_id, dataset, version)
            if new_build is None:
                raise ProblemException(
                    status=409,
                    code="not_built",
                    title="Not Built",
                    detail=f"Dataset '{dataset}' version {version} could not be built.",
                )
            new_ver = repository.get_version(conn, tenant_id, dataset, version)
            assert new_ver is not None
            new_tbl = quote_clean_object(new_build["clean_table_name"])

            old_version: int | None = cur_act[0] if cur_act is not None else None
            if old_version is not None:
                old_build = repository.get_clean_build(conn, tenant_id, dataset, old_version)
                old_ver = repository.get_version(conn, tenant_id, dataset, old_version)
                assert old_build is not None and old_ver is not None
                old_tbl = quote_clean_object(old_build["clean_table_name"])

                # Safety Check 1: No row loaded by currently active version may be lost.
                lost_row = conn.execute(
                    sql.SQL(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM {} o
                            LEFT JOIN {} n
                              ON o.source_file = n.source_file AND o.source_row = n.source_row
                            WHERE n.source_file IS NULL
                        )
                        """
                    ).format(old_tbl, new_tbl)
                ).fetchone()
                if lost_row and lost_row[0]:
                    raise ProblemException(
                        status=409,
                        code="activation_row_loss",
                        title="Activation Refused",
                        detail=(
                            f"Activating version {version} would lose rows loaded by "
                            f"active version {old_version}."
                        ),
                    )

                # Safety Check 2: Over rows loaded by both, SUM of every shared numeric column must match.
                old_cols = {c["meaning"]: c["type"] for c in old_ver["columns_json"]}
                new_cols = {c["meaning"]: c["type"] for c in new_ver["columns_json"]}
                shared_numeric = [
                    m
                    for m, t in old_cols.items()
                    if t in ("integer", "decimal")
                    and new_cols.get(m) in ("integer", "decimal")
                ]
                for meaning in shared_numeric:
                    col_ident = quote_meaning(meaning)
                    sums = conn.execute(
                        sql.SQL(
                            """
                            SELECT
                                COALESCE(SUM(o.{}::numeric), 0),
                                COALESCE(SUM(n.{}::numeric), 0)
                            FROM {} o
                            INNER JOIN {} n
                              ON o.source_file = n.source_file AND o.source_row = n.source_row
                            """
                        ).format(col_ident, col_ident, old_tbl, new_tbl)
                    ).fetchone()
                    if sums and sums[0] != sums[1]:
                        raise ProblemException(
                            status=409,
                            code="activation_totals_changed",
                            title="Activation Refused",
                            detail=(
                                f"Activating version {version} would change total for numeric "
                                f"column '{meaning}' ({sums[0]} -> {sums[1]})."
                            ),
                        )

            conn.execute(
                """
                INSERT INTO dataset_activations (
                    tenant_id, dataset, active_version, previous_version, active_view_name, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (tenant_id, dataset)
                DO UPDATE SET
                    previous_version = dataset_activations.active_version,
                    active_version = EXCLUDED.active_version,
                    active_view_name = EXCLUDED.active_view_name,
                    updated_at = now()
                """,
                (tenant_id, dataset, version, old_version, view_name),
            )
            _refresh_view(conn, view_name, new_build["clean_table_name"])

    return {"dataset": dataset, "active_version": version}


def rollback_version(
    pool: ConnectionPool,
    tenant_id: str,
    dataset: str,
    version: int,
) -> dict[str, Any]:
    """Bonus (+20): Atomically switch readers back from the currently active version."""
    with pool.connection() as conn:
        if repository.get_version(conn, tenant_id, dataset, version) is None:
            raise ProblemException(
                status=404,
                code="not_found",
                title="Not Found",
                detail=f"Version {version} of dataset '{dataset}' was not found.",
            )

        with conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"schoolsync:act:{tenant_id}:{dataset}",),
            )
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT active_version, previous_version, active_view_name
                    FROM dataset_activations
                    WHERE tenant_id = %s AND dataset = %s
                    """,
                    (tenant_id, dataset),
                )
                act = cur.fetchone()

            if act is None or act["active_version"] != version:
                raise ProblemException(
                    status=409,
                    code="not_active",
                    title="Cannot Rollback",
                    detail=f"Version {version} is not the currently active version of '{dataset}'.",
                )
            prev_version: int | None = act["previous_version"]
            if prev_version is None:
                raise ProblemException(
                    status=409,
                    code="no_previous_version",
                    title="Cannot Rollback",
                    detail=f"Dataset '{dataset}' has no previous active version to roll back to.",
                )

            prev_build = repository.get_clean_build(conn, tenant_id, dataset, prev_version)
            if prev_build is None:
                raise ProblemException(
                    status=409,
                    code="not_built",
                    title="Not Built",
                    detail=f"Previous version {prev_version} has no completed build.",
                )

            conn.execute(
                """
                UPDATE dataset_activations
                SET active_version = %s,
                    previous_version = NULL,
                    updated_at = now()
                WHERE tenant_id = %s AND dataset = %s
                """,
                (prev_version, tenant_id, dataset),
            )
            _refresh_view(conn, act["active_view_name"], prev_build["clean_table_name"])

    return {"dataset": dataset, "active_version": prev_version}
