from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_BASE_URI = "https://schoolsync.local/problems/"


class ProblemException(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str,
        result: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.result = result


def build_problem_response(
    status: int,
    code: str,
    title: str,
    detail: str,
    result: dict[str, Any] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"{PROBLEM_BASE_URI}{code}",
        "title": title,
        "status": status,
        "detail": detail,
    }
    if result is not None:
        body["result"] = result
    return JSONResponse(status_code=status, content=body, media_type=PROBLEM_MEDIA_TYPE)
