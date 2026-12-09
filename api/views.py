"""HTTP endpoints. Views only translate between HTTP and the services."""

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ledger.models import Account
from ledger.services import LedgerError
from providers.payouts import advance_transfer, create_payout_transfer
from security import audit
from transfers.models import Transfer
from transfers.services import create_transfer
from webhooks.models import WebhookEndpoint

from .errors import error_body, ledger_error_body
from .idempotency import KeyReusedForDifferentRequest, Outcome, fingerprint, run_once
from .representations import transfer_body
from .serializers import TransferRequestSerializer, WebhookEndpointRequestSerializer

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
            # Payouts stop at RESERVED here; the payout worker calls the provider.
            transfer = advance_transfer(outcome.transfer_id)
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
            common = {
                "source": data["source"],
                "amount": data["amount"],
                "currency": data["currency"],
                "description": data["description"],
                "created_by": client,
            }
            if "payout" in data:
                transfer = create_payout_transfer(**common, **data["payout"])
            else:
                transfer = create_transfer(**common, destination=data["destination"])
    except LedgerError as error:
        return Outcome(status.HTTP_422_UNPROCESSABLE_ENTITY, ledger_error_body(error))
    # 202 Accepted for payouts: the outcome comes later; follow it with GET.
    code = status.HTTP_202_ACCEPTED if "payout" in data else status.HTTP_201_CREATED
    return Outcome(code, transfer_body(transfer), transfer_id=transfer.id)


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


# --- Webhook endpoints (Bit 11) ------------------------------------------------------


def _endpoint_body(endpoint, *, include_secret=False) -> dict:
    body = {
        "id": endpoint.pk,
        "url": endpoint.url,
        "is_active": endpoint.is_active,
        "created_at": endpoint.created_at.isoformat(),
    }
    if include_secret:
        body["secret"] = endpoint.secret  # shown once, at creation; store it safely
    return body


class WebhookEndpointListView(APIView):
    def get(self, request):
        endpoints = WebhookEndpoint.objects.filter(client=request.user).order_by("id")
        return Response({"data": [_endpoint_body(e) for e in endpoints]})

    def post(self, request):
        serializer = WebhookEndpointRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        endpoint = WebhookEndpoint.objects.create(
            client=request.user,
            url=serializer.validated_data["url"],
            secret=WebhookEndpoint.new_secret(),
        )
        audit.record(
            "webhook_endpoint.created",
            actor=f"api_client:{request.user.pk}",
            target=f"webhook_endpoint:{endpoint.pk}",
            ip=audit.client_ip(request),
            details={"url": endpoint.url},  # never the secret
        )
        return Response(_endpoint_body(endpoint, include_secret=True), status=201)


class WebhookEndpointDetailView(APIView):
    def delete(self, request, endpoint_id):
        # Deactivated, not deleted: its delivery history stays.
        endpoint = get_object_or_404(WebhookEndpoint, pk=endpoint_id, client=request.user)
        endpoint.is_active = False
        endpoint.save(update_fields=["is_active"])
        audit.record(
            "webhook_endpoint.disabled",
            actor=f"api_client:{request.user.pk}",
            target=f"webhook_endpoint:{endpoint.pk}",
            ip=audit.client_ip(request),
        )
        return Response(status=204)
