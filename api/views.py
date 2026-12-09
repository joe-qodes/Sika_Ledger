"""HTTP endpoints. Views only translate between HTTP and the services."""

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ledger.models import Account
from ledger.services import CurrencyMismatch, LedgerError, Line, record_entry

from .errors import error_body, ledger_error_body
from .idempotency import KeyReusedForDifferentRequest, Outcome, fingerprint, run_once
from .serializers import TransferRequestSerializer

IDEMPOTENCY_HEADER = "Idempotency-Key"
MAX_KEY_LENGTH = 255


class TransferListView(APIView):
    def post(self, request):
        key = request.headers.get(IDEMPOTENCY_HEADER, "").strip()
        if not key or len(key) > MAX_KEY_LENGTH:
            return Response(
                error_body(
                    "idempotency_key_required",
                    f"Send a unique {IDEMPOTENCY_HEADER} header (1-{MAX_KEY_LENGTH} characters) "
                    "with every transfer, and reuse it only when retrying the same transfer.",
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Malformed requests are rejected before the key is claimed, so fixing
        # the request and resending it with the same key works.
        serializer = TransferRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        transfer = serializer.validated_data

        try:
            outcome = run_once(
                client=request.user,
                key=key,
                request_fingerprint=fingerprint(request.path, request.data),
                operation=lambda: _execute_transfer(transfer),
            )
        except KeyReusedForDifferentRequest:
            return Response(
                error_body(
                    "idempotency_key_reused",
                    "This idempotency key was already used for a different request.",
                ),
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        response = Response(outcome.body, status=outcome.status)
        if outcome.replayed:
            response["Idempotent-Replayed"] = "true"
        return response


def _execute_transfer(transfer: dict) -> Outcome:
    """Move the money; called by run_once inside its transaction."""
    lines = [
        Line(transfer["source"], -transfer["amount"]),
        Line(transfer["destination"], transfer["amount"]),
    ]
    description = (
        transfer["description"] or f"Transfer {transfer['source']} -> {transfer['destination']}"
    )
    try:
        # A savepoint: if the ledger refuses, only this inner block is undone,
        # and the refusal itself is still stored for the idempotency key.
        with transaction.atomic():
            # The client states the currency it means; a mismatch is refused,
            # never silently converted.
            currency = _currency_of(transfer["source"])
            if currency is not None and currency != transfer["currency"]:
                raise CurrencyMismatch(
                    f"request is in {transfer['currency']}, but the accounts use {currency}"
                )
            entry = record_entry(description, lines)
    except LedgerError as error:
        return Outcome(status.HTTP_422_UNPROCESSABLE_ENTITY, ledger_error_body(error))

    body = {
        "id": entry.pk,
        "status": "completed",
        "source": transfer["source"],
        "destination": transfer["destination"],
        "amount": transfer["amount"],
        "currency": transfer["currency"],
        "description": description,
        "created_at": entry.created_at.isoformat(),
    }
    return Outcome(status.HTTP_201_CREATED, body, entry_id=entry.pk)


def _currency_of(account_code: str) -> str | None:
    return Account.objects.filter(code=account_code).values_list("currency", flat=True).first()


class AccountDetailView(APIView):
    def get(self, request, code):
        account = get_object_or_404(Account, code=code)
        return Response(
            {
                "code": account.code,
                "name": account.name,
                "kind": account.kind,
                "currency": account.currency,
                "balance": account.balance,
            }
        )
