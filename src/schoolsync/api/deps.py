from __future__ import annotations

from fastapi import Header, Request
from psycopg_pool import ConnectionPool

from schoolsync.api.problems import ProblemException


def require_tenant(
    tenant: str,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
) -> str:
    """Single-point multi-tenant auth dependency applied to all tenant routes.

    - Missing or unknown X-Api-Key -> 401 Unauthorized.
    - Valid key accessing another tenant's path -> 404 Not Found (never 403).
    """
    api_keys: dict[str, str] = request.app.state.api_keys
    if not x_api_key or x_api_key not in api_keys:
        raise ProblemException(
            status=401,
            code="unauthorized",
            title="Unauthorized",
            detail="Missing or invalid X-Api-Key header.",
        )

    key_tenant = api_keys[x_api_key]
    request.state.tenant_id = key_tenant

    if key_tenant != tenant:
        raise ProblemException(
            status=404,
            code="not_found",
            title="Not Found",
            detail="The requested resource was not found.",
        )

    return key_tenant


def get_pool(request: Request) -> ConnectionPool:
    return request.app.state.db_pool
