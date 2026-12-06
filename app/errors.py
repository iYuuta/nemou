"""Port of lib/errors.ts.

`AppError` carries an HTTP status code + a stable machine code, exactly like the
TS class. `to_http_error` mirrors `toHttpError`: an AppError maps to its own
status/code, anything else collapses to a generic 500.
"""

from __future__ import annotations


class AppError(Exception):
    def __init__(self, message: str, status_code: int, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def to_http_error(error: object) -> tuple[int, dict[str, str]]:
    if isinstance(error, AppError):
        return error.status_code, {"error": error.message, "code": error.code}
    return 500, {"error": "Internal server error", "code": "INTERNAL_ERROR"}
