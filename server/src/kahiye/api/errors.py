import secrets
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from kahiye.contracts.routing import clean_loc
from kahiye.outbound.intents import IntentError

REQUEST_ID_HEADER = "X-Kahiye-Request-Id"
HTTP_CODES = {404: "not_found", 405: "method_not_allowed"}
logger = structlog.get_logger()


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        errors: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status, self.code, self.message, self.errors, self.headers = status, code, message, errors, headers


def new_request_id() -> str:
    return "req_" + secrets.token_hex(10)


def error_body(code: str, message: str, errors: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    if errors is not None:
        body["errors"] = errors
    return body


async def validation_failed(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    errors = [{"loc": list(clean_loc(e["loc"])), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return JSONResponse(error_body("validation_failed", "the request is invalid", errors), status_code=422)


async def refused(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, ApiError | IntentError)
    errors = exc.errors
    headers = exc.headers if isinstance(exc, ApiError) else None
    return JSONResponse(error_body(exc.code, exc.message, errors), status_code=exc.status, headers=headers)


async def http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)
    code = HTTP_CODES.get(exc.status_code, "http_error")
    return JSONResponse(error_body(code, str(exc.detail)), status_code=exc.status_code, headers=exc.headers)


def install(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_failed)
    app.add_exception_handler(ApiError, refused)
    app.add_exception_handler(IntentError, refused)
    app.add_exception_handler(HTTPException, http_error)

    @app.middleware("http")
    async def request_id(request: Request, call_next: RequestResponseEndpoint) -> Response:
        rid = new_request_id()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("api_unhandled_error", method=request.method, path=request.url.path, request_id=rid)
            body = error_body("internal_error", "the request could not be completed")
            response = JSONResponse(body, status_code=500)
        response.headers[REQUEST_ID_HEADER] = rid
        return response
