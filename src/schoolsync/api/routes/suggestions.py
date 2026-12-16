from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from psycopg_pool import ConnectionPool

from schoolsync.api.deps import get_pool, require_tenant
from schoolsync.api.problems import ProblemException
from schoolsync.api.schemas import ApprovalIn, SuggestionIn, validate_merged_columns
from schoolsync.db import repository
from schoolsync.domain.checks import data_checks_passed, decide_suggestion, evaluate_suggestion
from schoolsync.domain.models import ColumnSpec
from schoolsync.domain.versioning import apply_column_overrides, classify_change

router = APIRouter()


@router.post("/suggestions", status_code=201)
def create_suggestion(
    payload: SuggestionIn,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    if payload.tenant_id is not None and payload.tenant_id != tenant_id:
        raise ProblemException(
            status=422,
            code="tenant_mismatch",
            title="Tenant Mismatch",
            detail="tenant_id in request body does not match the path tenant.",
        )

    columns = [c.to_spec() for c in payload.columns]

    with pool.connection() as conn:
        if not repository.dataset_exists(conn, tenant_id, payload.dataset):
            raise ProblemException(
                status=404,
                code="not_found",
                title="Dataset Not Found",
                detail=f"No raw records found for dataset '{payload.dataset}'.",
            )

        checks = evaluate_suggestion(
            columns,
            repository.iter_raw_rows(conn, tenant_id, payload.dataset),
        )

        return repository.save_new_suggestion(
            conn=conn,
            tenant_id=tenant_id,
            dataset=payload.dataset,
            columns=columns,
            checks=checks,
            decision_fn=decide_suggestion,
        )


@router.get("/suggestions/{suggestion_id}")
def get_suggestion(
    suggestion_id: str,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    with pool.connection() as conn:
        row = repository.get_suggestion(conn, tenant_id, suggestion_id)
    if row is None:
        raise ProblemException(
            status=404,
            code="not_found",
            title="Suggestion Not Found",
            detail=f"Suggestion '{suggestion_id}' was not found.",
        )
    return {
        "suggestion_id": row["suggestion_id"],
        "dataset": row["dataset"],
        "decision": row["decision"],
        "version": row["version"],
        "change_type": row["change_type"],
        "checks": row["checks_json"],
    }


@router.post("/suggestions/{suggestion_id}/approve")
def approve_suggestion(
    suggestion_id: str,
    payload: ApprovalIn,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    with pool.connection() as conn:
        row = repository.get_suggestion(conn, tenant_id, suggestion_id)
        if row is None:
            raise ProblemException(
                status=404,
                code="not_found",
                title="Suggestion Not Found",
                detail=f"Suggestion '{suggestion_id}' was not found.",
            )

        if row["decision"] == "approved":
            raise ProblemException(
                status=409,
                code="already_approved",
                title="Suggestion Already Approved",
                detail=f"Suggestion '{suggestion_id}' has already been approved.",
            )

        base_cols = [ColumnSpec.from_dict(c) for c in row["columns_json"]]
        overrides = [o.model_dump(exclude_unset=True) for o in payload.columns]
        try:
            merged_cols = apply_column_overrides(base_cols, overrides)
            validate_merged_columns(merged_cols)
        except ValueError as exc:
            raise ProblemException(
                status=422,
                code="invalid_override",
                title="Invalid Column Override",
                detail=str(exc),
            ) from exc

        dataset: str = row["dataset"]
        if not repository.dataset_exists(conn, tenant_id, dataset):
            raise ProblemException(
                status=404,
                code="not_found",
                title="Dataset Not Found",
                detail=f"No raw records found for dataset '{dataset}'.",
            )

        checks = evaluate_suggestion(
            merged_cols,
            repository.iter_raw_rows(conn, tenant_id, dataset),
        )

        if not data_checks_passed(checks):
            latest = repository.get_latest_version(conn, tenant_id, dataset)
            prev_specs = (
                [ColumnSpec.from_dict(c) for c in latest["columns_json"]]
                if latest is not None
                else None
            )
            change_type, change_needs_review = classify_change(prev_specs, merged_cols)
            decision = decide_suggestion(checks, change_needs_review)
            result = {
                "suggestion_id": suggestion_id,
                "dataset": dataset,
                "decision": decision,
                "version": None,
                "change_type": change_type,
                "checks": [c.to_dict() for c in checks],
            }
            raise ProblemException(
                status=409,
                code="checks_failed",
                title="Data Checks Failed",
                detail="One or more required data checks still fail; nothing was saved.",
                result=result,
            )

        return repository.approve_existing_suggestion(
            conn=conn,
            tenant_id=tenant_id,
            suggestion_id=suggestion_id,
            dataset=dataset,
            columns=merged_cols,
            checks=checks,
            approved_by=payload.approved_by,
        )
