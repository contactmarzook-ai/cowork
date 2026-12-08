"""Typed API errors (SPEC §4)."""
from __future__ import annotations

from typing import Any


class CoworkError(Exception):
    code = "INTERNAL"
    status = 500

    def __init__(self, message: str, details: dict[str, Any] | None = None, *, code: str | None = None,
                 status: int | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}
        if code:
            self.code = code
        if status:
            self.status = status

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}


class NotFound(CoworkError):
    code, status = "NOT_FOUND", 404


class ValidationFailed(CoworkError):
    code, status = "VALIDATION_ERROR", 422


class SandboxViolation(CoworkError):
    code, status = "SANDBOX_VIOLATION", 403

    def __init__(self, path: str, reason: str = "Path is outside approved workspaces"):
        super().__init__(reason, {"path": str(path)})
        self.path = str(path)
        self.reason = reason


class OutlookUnavailable(CoworkError):
    code, status = "OUTLOOK_UNAVAILABLE", 409


class ModelNotReady(CoworkError):
    code, status = "MODEL_NOT_READY", 503


class LLMError(CoworkError):
    code, status = "LLM_ERROR", 502


class Conflict(CoworkError):
    code, status = "CONFLICT", 409
