"""The public JSON shape of our objects, shared by API responses and webhooks (Bit 11)."""

from transfers.models import Transfer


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
        "payout": _payout_body(transfer),
    }


def _payout_body(transfer: Transfer) -> dict | None:
    payout = getattr(transfer, "payout", None)  # None for internal transfers
    if payout is None:
        return None
    return {
        "provider": payout.provider,
        "account_number": payout.account_number,
        "status": payout.status,
        "provider_reference": payout.provider_reference or None,
    }
