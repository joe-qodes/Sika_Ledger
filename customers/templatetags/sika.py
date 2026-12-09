"""Template filters for money and transfer states, in words a customer understands."""

from django import template

from notifications.handlers import money

register = template.Library()

STATUS = {
    "initiated": "Processing",
    "reserved": "Processing",
    "completed": "Completed",
    "failed": "Failed",
    "reversed": "Reversed: the money was returned to you",
}
REASONS = {
    "insufficient_funds": "There wasn't enough money in the wallet.",
    "velocity_limit": "This would go over your daily or hourly sending limit.",
}


@register.filter
def ghs(pesewas):
    """1250 -> 'GHS 12.50'; -1250 -> '-GHS 12.50'.

    The sign is handled here because divmod rounds towards minus infinity:
    divmod(-1250, 100) is (-13, 50), which would print 'GHS -13.50'.
    """
    pesewas = int(pesewas)
    return ("-" if pesewas < 0 else "") + money(abs(pesewas), "GHS")


@register.filter
def status_label(transfer):
    return STATUS.get(transfer.state, transfer.state)


@register.filter
def reason_label(transfer):
    if transfer.state == "reversed":
        return "The other provider refused the payment, so your money was returned."
    return REASONS.get(transfer.failure_reason, "The transfer could not be completed.")


@register.filter
def counterparty(transfer, wallet):
    """Who the other side was, from this wallet's point of view."""
    if transfer.source_id == wallet.pk:
        if transfer.destination.kind == "settlement":  # a cash-out to another provider
            return transfer.description
        return f"To {transfer.destination.name}"
    return f"From {transfer.source.name}"
