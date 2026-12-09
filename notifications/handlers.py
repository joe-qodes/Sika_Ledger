"""Turning transfer events into customer notifications (Bit 8).

This is a CONSUMER: it learns about transfers only from events, never by
reading the transfers tables. That keeps it independent, so it could run
as a separate service with its own database.
"""

from .models import Notification

CONSUMER_NAME = "notifications"


def money(amount: int, currency: str) -> str:
    cedis, pesewas = divmod(amount, 100)  # integers only, as everywhere else
    return f"{currency} {cedis:,}.{pesewas:02d}"


def handle_transfer_event(event: dict) -> None:
    data = event["data"]
    amount = money(data["amount"], data["currency"])
    short_id = data["transfer_id"][:8]
    payout = data.get("payout")
    recipient = (
        f"{payout['account_number']} ({payout['provider']})" if payout else data["destination"]
    )
    texts = {}

    match event["type"]:
        case "transfer.completed":
            texts[data["source"]] = f"You sent {amount} to {recipient}. Ref {short_id}."
            texts[data["destination"]] = (
                f"You received {amount} from {data['source']}. Ref {short_id}."
            )
        case "transfer.failed":
            reason = data["reason"].replace("_", " ")
            texts[data["source"]] = f"Your transfer of {amount} failed: {reason}. Ref {short_id}."
        case "transfer.reversed":
            texts[data["source"]] = (
                f"Your transfer of {amount} was reversed and refunded. Ref {short_id}."
            )
        case _:
            return  # initiated, reserved: nothing to tell the customer

    if payout:
        texts.pop(data["destination"], None)  # our settlement account isn't a customer

    Notification.objects.bulk_create(
        Notification(account_code=code, transfer_id=data["transfer_id"], text=text)
        for code, text in texts.items()
    )
