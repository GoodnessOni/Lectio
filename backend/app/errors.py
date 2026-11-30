"""API error shape from the contract: {error:{code,message,retryable}}."""

from __future__ import annotations

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.requests import Request


class AppError(Exception):
    def __init__(
        self, status_code: int, code: str, message: str, retryable: bool = False, details: dict | None = None,
        headers: dict | None = None,
    ):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details
        self.headers = headers
        super().__init__(message)

    def as_body(self) -> dict:
        body = {
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
            }
        }
        if self.details:
            body["error"]["details"] = self.details
        return body


def http_error(status_code: int, code: str, message: str, retryable: bool = False) -> AppError:
    return AppError(status_code, code, message, retryable)


async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.as_body(), headers=exc.headers)


async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    code = "http_error"
    if exc.status_code == 401:
        code = "unauthorized"
    elif exc.status_code == 404:
        code = "not_found"
    elif exc.status_code == 409:
        code = "conflict"
    elif exc.status_code == 400:
        code = "bad_request"
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": code, "message": message, "retryable": False}},
    )


async def unhandled_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "internal_error",
                "message": "Unexpected server error.",
                "retryable": True,
            }
        },
    )


async def storage_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
    """The media store (for example Supabase Storage) is down or refused. Nothing in the message is a secret."""
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "storage_unavailable",
                "message": "Lectio could not reach its file storage. Try again in a moment.",
                "retryable": True,
            }
        },
    )
