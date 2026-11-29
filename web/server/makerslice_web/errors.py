"""Errors with a German message the page shows as is (API.md 1.2)."""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, title: str | None = None,
                 field: str | None = None, details: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.title = title
        self.field = field
        self.details = details

    def to_json(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, "title": self.title,
                          "field": self.field, "details": self.details}}


def invalid(message: str, field: str | None = None) -> ApiError:
    return ApiError(400, "invalid", message, field=field)


def not_found(message: str = "Nicht gefunden.") -> ApiError:
    return ApiError(404, "not_found", message)


UNAUTHORIZED_TEXT = "Nur über Tailscale erreichbar."
FORBIDDEN_ORIGIN_TEXT = "Anfrage von einer fremden Seite abgelehnt."
INTERNAL_TEXT = "Interner Fehler – Details im Journal (journalctl -u makerslice-web)."


# --- Errors of the printer drivers (ports of PrinterException & Co. in Model.kt) -------------------------------------

class PrinterError(Exception):
    """The printer refused or answered unexpectedly; message is German and complete."""

    status = 502
    code = "rejected"

    def api(self, title: str | None = None) -> ApiError:
        return ApiError(self.status, self.code, str(self), title=title)


class UnreachableError(PrinterError):
    code = "unreachable"

    def __init__(self, reason: str) -> None:
        super().__init__(f"Drucker nicht erreichbar: {reason}")


class UnsupportedError(PrinterError):
    status = 409
    code = "unsupported"


class PrinterTimeout(PrinterError):
    status = 504
    code = "timeout"

    def __init__(self, message: str = "Der Drucker antwortet nicht (Zeitüberschreitung).") -> None:
        super().__init__(message)


class WrongPrinterModel(PrinterError):
    status = 422
    code = "wrong_printer_model"
