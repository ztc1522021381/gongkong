"""统一业务错误编号（阶段 6.7）。

设计原则：
  - 每种业务错误携带稳定 `code`、HTTP `status` 与面向用户的中文 `message`；
  - 接口层可统一返回 `{code, message, request_id}`，前端按 `code` 判断而非匹配错误文字。
"""

from __future__ import annotations


class AppError(Exception):
    code: str = "internal_error"
    status: int = 500

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status

    def to_payload(self, request_id: str = "") -> dict:
        return {
            "error": self.message,
            "code": self.code,
            "message": self.message,
            "request_id": request_id,
        }


class AuthRequiredError(AppError):
    code = "auth_required"
    status = 401


class ForbiddenError(AppError):
    code = "forbidden"
    status = 403


class ConflictError(AppError):
    code = "conflict"
    status = 409


class CreditExhaustedError(AppError):
    code = "credit_exhausted"
    status = 402


class LimitExceededError(AppError):
    code = "limit_exceeded"
    status = 400
