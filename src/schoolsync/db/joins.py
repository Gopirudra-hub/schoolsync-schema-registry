from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

from schoolsync.api.problems import ProblemException
from schoolsync.db import repository
from schoolsync.db.identifiers import quote_clean_object, quote_meaning

SAFE_MIN_MATCH_RATE = 0.95


def _resolve_join_side(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
    meaning: str,
    version: int | None,
) -> tuple[str, str, str]:
    """Return ``(clean_table_name, meaning, col_type)`` for one side of a join."""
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

    col_type: str | None = None
    for c in ver_row["columns_json"]:
        if c["meaning"] == meaning:
            col_type = c["type"]
            break

    if col_type is None:
        raise ProblemException(
            status=422,
            code="column_not_found",
            title="Invalid Join Column",
            detail=(
                f"Column meaning '{meaning}' does not exist in dataset '{dataset}' "
                f"version {build['version']}."
            ),
        )

    return build["clean_table_name"], meaning, col_type


def check_join_safety(
    conn: psycopg.Connection,
    tenant_id: str,
    left_dataset: str,
    left_column: str,
    left_version: int | None,
    right_dataset: str,
    right_column: str,
    right_version: int | None,
) -> dict[str, Any]:
    """Compute join cardinality, match rate, and double-counting risk directly from clean tables."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")

        l_tbl_name, l_meaning, l_type = _resolve_join_side(
            conn, tenant_id, left_dataset, left_column, left_version
        )
        r_tbl_name, r_meaning, r_type = _resolve_join_side(
            conn, tenant_id, right_dataset, right_column, right_version
        )

        if l_type != r_type:
            raise ProblemException(
                status=422,
                code="type_mismatch",
                title="Column Type Mismatch",
                detail=(
                    f"Cannot join '{left_dataset}.{l_meaning}' ({l_type}) with "
                    f"'{right_dataset}.{r_meaning}' ({r_type})."
                ),
            )

        ltbl = quote_clean_object(l_tbl_name)
        rtbl = quote_clean_object(r_tbl_name)
        lcol = quote_meaning(l_meaning)
        rcol = quote_meaning(r_meaning)

        query = sql.SQL(
            """
            WITH l_stats AS (
                SELECT
                    COUNT(*) AS left_rows,
                    COUNT({lcol}) AS left_non_null,
                    COUNT(DISTINCT {lcol}) AS left_distinct
                FROM {ltbl}
            ),
            r_counts AS (
                SELECT {rcol} AS k, COUNT(*) AS cnt
                FROM {rtbl}
                WHERE {rcol} IS NOT NULL
                GROUP BY {rcol}
            ),
            r_stats AS (
                SELECT
                    COUNT(*) AS right_rows,
                    COUNT({rcol}) AS right_non_null,
                    COUNT(DISTINCT {rcol}) AS right_distinct
                FROM {rtbl}
            ),
            j_stats AS (
                SELECT
                    COUNT(*) FILTER (WHERE r.cnt IS NOT NULL) AS matched_left,
                    COALESCE(BOOL_OR(r.cnt > 1), FALSE) AS double_counts
                FROM {ltbl} l
                LEFT JOIN r_counts r ON l.{lcol} = r.k
                WHERE l.{lcol} IS NOT NULL
            )
            SELECT
                l_stats.left_rows,
                r_stats.right_rows,
                (l_stats.left_non_null = l_stats.left_distinct) AS left_unique,
                (r_stats.right_non_null = r_stats.right_distinct) AS right_unique,
                CASE
                    WHEN l_stats.left_non_null = 0 THEN 0.0
                    ELSE (j_stats.matched_left::double precision / l_stats.left_non_null::double precision)
                END AS match_rate,
                j_stats.double_counts
            FROM l_stats, r_stats, j_stats
            """
        ).format(ltbl=ltbl, rtbl=rtbl, lcol=lcol, rcol=rcol)

        row = conn.execute(query).fetchone()
        assert row is not None

    left_rows = int(row[0])
    right_rows = int(row[1])
    left_unique = bool(row[2])
    right_unique = bool(row[3])
    match_rate = float(row[4])
    double_counts = bool(row[5])

    if left_unique and right_unique:
        kind = "one_to_one"
    elif not left_unique and right_unique:
        kind = "many_to_one"
    elif left_unique and not right_unique:
        kind = "one_to_many"
    else:
        kind = "many_to_many"

    decision = "safe" if (not double_counts and match_rate >= SAFE_MIN_MATCH_RATE) else "unsafe"

    return {
        "left_rows": left_rows,
        "right_rows": right_rows,
        "left_unique": left_unique,
        "right_unique": right_unique,
        "match_rate": match_rate,
        "kind": kind,
        "double_counts": double_counts,
        "decision": decision,
    }
