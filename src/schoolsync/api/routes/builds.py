from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from psycopg_pool import ConnectionPool

from schoolsync.api.deps import get_pool, require_tenant
from schoolsync.api.problems import ProblemException
from schoolsync.api.schemas import BuildRequestIn
from schoolsync.db import builder, repository

router = APIRouter()


@router.post("/datasets/{dataset}/builds", status_code=202)
def start_build(
    dataset: str,
    payload: BuildRequestIn,
    request: Request,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, str]:
    with pool.connection() as conn:
        if repository.get_version(conn, tenant_id, dataset, payload.version) is None:
            raise ProblemException(
                status=404,
                code="not_found",
                title="Version Not Found",
                detail=f"Version {payload.version} of dataset '{dataset}' was not found.",
            )
        job_id = repository.create_build_job(conn, tenant_id, dataset, payload.version)

    request.app.state.build_executor.submit(
        builder.run_build_background,
        pool,
        tenant_id,
        dataset,
        payload.version,
        job_id,
    )
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
def get_job(
    job_id: str,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    with pool.connection() as conn:
        job = repository.get_build_job(conn, tenant_id, job_id)
    if job is None:
        raise ProblemException(
            status=404,
            code="not_found",
            title="Job Not Found",
            detail=f"Job '{job_id}' was not found.",
        )
    return job


@router.get("/datasets/{dataset}/rows")
def get_clean_rows(
    dataset: str,
    version: int | None = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: str | None = Query(default=None),
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    return builder.fetch_clean_rows_page(
        pool=pool,
        tenant_id=tenant_id,
        dataset=dataset,
        version=version,
        limit=limit,
        cursor=cursor,
    )


@router.get("/datasets/{dataset}/rejected")
def get_rejected_rows(
    dataset: str,
    version: int = Query(..., ge=1),
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: str | None = Query(default=None),
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    return builder.fetch_rejected_page(
        pool=pool,
        tenant_id=tenant_id,
        dataset=dataset,
        version=version,
        limit=limit,
        cursor=cursor,
    )
