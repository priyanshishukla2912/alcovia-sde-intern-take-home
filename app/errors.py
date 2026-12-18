"""Structured tool error types matching the service error contract."""

VALID_ERROR_CODES = frozenset({
    "forbidden",
    "not_found",
    "invalid_request",
    "needs_clarification",
})


class ToolError(Exception):
    """Domain or validation error returned as {"ok": false, "error": {...}}."""

    def __init__(self, code: str, message: str) -> None:
        if code not in VALID_ERROR_CODES:
            raise ValueError(f"Unsupported error code: {code}")
        self.code = code
        self.message = message
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}
