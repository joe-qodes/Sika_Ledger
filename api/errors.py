"""One error format for every API response.

    {"error": {"code": "insufficient_funds", "message": "...", "details": {...}}}

`code` is stable and meant for programs; `message` is for humans and may change.
"""

from django.core.exceptions import PermissionDenied
from django.http import Http404
from rest_framework import exceptions
from rest_framework.views import exception_handler as drf_exception_handler

from ledger.services import (
    CurrencyMismatch,
    InsufficientFunds,
    InvalidEntry,
    LedgerError,
    UnknownAccount,
)
from providers.payouts import UnknownProvider

LEDGER_ERROR_CODES = {
    UnknownProvider: "unknown_provider",
    InsufficientFunds: "insufficient_funds",
    UnknownAccount: "unknown_account",
    CurrencyMismatch: "currency_mismatch",
    InvalidEntry: "invalid_entry",
}


def error_body(code: str, message: str, details=None) -> dict:
    body = {"error": {"code": code, "message": message}}
    if details:
        body["error"]["details"] = details
    return body


def ledger_error_body(error: LedgerError) -> dict:
    code = LEDGER_ERROR_CODES.get(type(error), "ledger_error")
    details = None
    if isinstance(error, InsufficientFunds):
        details = {"account": error.account_code, "balance": error.balance}
    return error_body(code, str(error), details)


def exception_handler(exc, context):
    """Wrap DRF's errors (validation, authentication, ...) in the common format."""
    # Django's own Http404 and PermissionDenied aren't DRF exceptions; convert
    # them to DRF's equivalents first, as DRF itself does internally.
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, PermissionDenied):
        exc = exceptions.PermissionDenied()

    response = drf_exception_handler(exc, context)
    if response is None:
        return None  # not an API error: let Django report it as a 500

    if isinstance(exc, exceptions.ValidationError):
        response.data = error_body("invalid_request", "The request is invalid.", response.data)
    else:
        codes = exc.get_codes()
        response.data = error_body(codes if isinstance(codes, str) else "error", str(exc.detail))
    return response
