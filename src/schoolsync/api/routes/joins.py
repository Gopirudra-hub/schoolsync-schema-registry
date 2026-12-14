from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from psycopg_pool import ConnectionPool

from schoolsync.api.deps import get_pool, require_tenant
from schoolsync.api.schemas import JoinCheckIn
from schoolsync.db.joins import check_join_safety

router = APIRouter()


@router.post("/joins/check")
def check_join(
    payload: JoinCheckIn,
    tenant_id: str = Depends(require_tenant),
    pool: ConnectionPool = Depends(get_pool),
) -> dict[str, Any]:
    with pool.connection() as conn:
        return check_join_safety(
            conn=conn,
            tenant_id=tenant_id,
            left_dataset=payload.left.dataset,
            left_column=payload.left.column,
            left_version=payload.left.version,
            right_dataset=payload.right.dataset,
            right_column=payload.right.column,
            right_version=payload.right.version,
        )
