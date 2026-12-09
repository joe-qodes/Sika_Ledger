"""HTTP endpoints. Views only translate between HTTP and the services."""

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ledger.models import Account
from ledger.services import LedgerError
from transfers.models import Transfer
from transfers.services import create_transfer, process_internal_transfer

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
        data = serializer.validated_data

        # Step 1: create the transfer and store it with the key, in one commit.
        try:
            outcome = run_once(
                client=request.user,
                key=key,
                request_fingerprint=fingerprint(request.path, request.data),
                operation=lambda: _create(data, request.user),
            )
        except KeyReusedForDifferentRequest:
            return Response(
                error_body(
                    "idempotency_key_reused",
                    "This idempotency key was already used for a different request.",
                ),
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        if outcome.transfer_id is None:
            body = outcome.body  # the request was refused; the refusal is the answer
        else:
            # Step 2: move the transfer forward. Each step commits on its own;
            # on a retry this RESUMES a transfer an earlier attempt left unfinished.
            transfer = process_internal_transfer(outcome.transfer_id)
            # Step 3: answer with the transfer as it is now.
            body = transfer_body(transfer)

        response = Response(body, status=outcome.status)
        if outcome.replayed:
            response["Idempotent-Replayed"] = "true"
        return response


def _create(data: dict, client) -> Outcome:
    """Called by run_once inside its transaction."""
    try:
        with transaction.atomic():  # savepoint: a refusal undoes only this block
            transfer = create_transfer(
                source=data["source"],
                destination=data["destination"],
                amount=data["amount"],
                currency=data["currency"],
                description=data["description"],
                created_by=client,
            )
    except LedgerError as error:
        return Outcome(status.HTTP_422_UNPROCESSABLE_ENTITY, ledger_error_body(error))
    return Outcome(status.HTTP_201_CREATED, transfer_body(transfer), transfer_id=transfer.id)


def transfer_body(transfer: Transfer) -> dict:
    return {
        "id": str(transfer.id),
        "status": transfer.state,
        "failure_reason": transfer.failure_reason or None,
        "source": transfer.source.code,
        "destination": transfer.destination.code,
        "amount": transfer.amount,
        "currency": transfer.currency,
        "description": transfer.description,
        "created_at": transfer.created_at.isoformat(),
        "updated_at": transfer.updated_at.isoformat(),
    }


class TransferDetailView(APIView):
    def get(self, request, transfer_id):
        # A client can see only the transfers it created. Someone else's
        # transfer gives 404, not 403, so its existence isn't revealed.
        transfer = get_object_or_404(
            Transfer.objects.select_related("source", "destination"),
            pk=transfer_id,
            created_by=request.user,
        )
        return Response(transfer_body(transfer))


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
