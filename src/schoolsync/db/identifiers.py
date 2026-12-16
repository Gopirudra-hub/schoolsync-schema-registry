from __future__ import annotations

import hashlib
import re
import uuid

from psycopg import sql

from schoolsync.domain.models import COLUMN_TYPES, MEANINGS

CLEAN_SCHEMA = "clean_data"

_SAFE_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")

SQL_TYPE_MAP: dict[str, str] = {
    "text": "TEXT",
    "integer": "BIGINT",
    "decimal": "NUMERIC",
    "date": "DATE",
    "boolean": "BOOLEAN",
}


def quote_meaning(meaning: str) -> sql.Identifier:
    """Validate against the closed Meaning enum and return a safely quoted SQL identifier."""
    if meaning not in MEANINGS:
        raise ValueError(f"Disallowed column meaning: {meaning!r}")
    return sql.Identifier(meaning)


def sql_type_for(col_type: str) -> sql.SQL:
    """Validate against the closed ColumnType enum and return the PostgreSQL column type."""
    if col_type not in COLUMN_TYPES:
        raise ValueError(f"Disallowed column type: {col_type!r}")
    return sql.SQL(SQL_TYPE_MAP[col_type])


def validate_internal_name(name: str) -> str:
    if not _SAFE_IDENT_RE.match(name):
        raise ValueError(f"Unsafe internal PostgreSQL identifier: {name!r}")
    return name


def quote_clean_object(name: str) -> sql.Identifier:
    """Return safely quoted ``clean_data.<name>`` identifier after allowlist validation."""
    validate_internal_name(name)
    return sql.Identifier(CLEAN_SCHEMA, name)


def _dataset_digest(tenant_id: str, dataset: str) -> str:
    return hashlib.sha256(f"{tenant_id}:{dataset}".encode("utf-8")).hexdigest()[:12]


def make_build_table_names(tenant_id: str, dataset: str, version: int) -> tuple[str, str]:
    """Generate unique, server-owned table names for one clean-table build.

    Never embeds raw user strings directly into SQL identifiers.
    """
    digest = _dataset_digest(tenant_id, dataset)
    tag = uuid.uuid4().hex[:8]
    clean_name = validate_internal_name(f"tbl_{digest}_v{version}_{tag}")
    rejected_name = validate_internal_name(f"rej_{digest}_v{version}_{tag}")
    return clean_name, rejected_name


def make_active_view_name(tenant_id: str, dataset: str) -> str:
    """Generate deterministic safe PostgreSQL view name for a tenant's dataset."""
    digest = _dataset_digest(tenant_id, dataset)
    return validate_internal_name(f"act_{digest}")
