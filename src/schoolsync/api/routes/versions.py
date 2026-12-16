from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from psycopg_pool import ConnectionPool

from schoolsync.api.deps import get_pool, require_tenant
from schoolsync.api.problems import ProblemException
from schoolsync.db import builder, repository

router = APIRouter()


@router.get("/datasets/{dataset}/versions")
def list_dataset_versions(
    dataset: str,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    with pool.connection() as conn:
        versions = repository.list_versions(conn, tenant_id, dataset)
        if not versions and not repository.dataset_exists(conn, tenant_id, dataset):
            raise ProblemException(
                status=404,
                code="not_found",
                title="Dataset Not Found",
                detail=f"Dataset '{dataset}' was not found.",
            )
    return {
        "dataset": dataset,
        "versions": [
            {
                "version": v["version"],
                "change_type": v["change_type"],
                "created_at": v["created_at"].isoformat(),
            }
            for v in versions
        ],
    }


@router.get("/datasets/{dataset}/versions/{version}")
def get_dataset_version(
    dataset: str,
    version: int,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    with pool.connection() as conn:
        row = repository.get_version(conn, tenant_id, dataset, version)
    if row is None:
        raise ProblemException(
            status=404,
            code="not_found",
            title="Version Not Found",
            detail=f"Version {version} of dataset '{dataset}' was not found.",
        )
    return {
        "dataset": row["dataset"],
        "version": row["version"],
        "change_type": row["change_type"],
        "columns": row["columns_json"],
        "created_at": row["created_at"].isoformat(),
    }


@router.post("/datasets/{dataset}/versions/{version}/activate")
def activate_dataset_version(
    dataset: str,
    version: int,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    return builder.activate_version(pool, tenant_id, dataset, version)


@router.post("/datasets/{dataset}/versions/{version}/rollback")
def rollback_dataset_version(
    dataset: str,
    version: int,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    return builder.rollback_version(pool, tenant_id, dataset, version)
