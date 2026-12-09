"""Forms for the customer web app (Bit 15)."""

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm

from security import audit
from security.ratelimit import hit, peek

from .services import InvalidInput, normalise_phone

LOCKED = (
    "Too many failed sign-in attempts. Wait 15 minutes, then try again, "
    "or visit an agent to reset your password."
)


class PhoneSignInForm(AuthenticationForm):
    """Sign in with phone number + password, with limits on failed attempts.

    Failures are counted per phone (stops guessing one person's password) and per
    IP address (stops one attacker trying a common password on many phones).
    Every message is the same whether or not the phone has a wallet, so the form
    doesn't reveal who is a customer.
    """

    username = forms.CharField(label="Phone number", max_length=16)

    def clean(self):
        try:
            phone = normalise_phone(self.cleaned_data.get("username", ""))
        except InvalidInput:
            phone = (self.cleaned_data.get("username") or "")[:16]
        self.cleaned_data["username"] = phone
        ip = audit.client_ip(self.request) if self.request else None
        per_phone, per_ip, window = settings.SIGN_IN_FAILURE_LIMITS
        keys = [(f"signin-fail:phone:{phone}", per_phone), (f"signin-fail:ip:{ip}", per_ip)]

        if any(peek(key, window) >= limit for key, limit in keys):
            raise forms.ValidationError(LOCKED, code="locked")
        try:
            cleaned = super().clean()  # checks the password
        except forms.ValidationError:
            counts = [hit(key, window)[0] for key, _ in keys]
            audit.record("customer.sign_in_failed", actor="anonymous", target=phone, ip=ip)
            if any(count == limit for count, (_, limit) in zip(counts, keys, strict=True)):
                audit.record("customer.sign_in_locked", actor="anonymous", target=phone, ip=ip)
            raise
        if not hasattr(self.user_cache, "customer"):
            # Staff accounts sign in at /admin/, never into the customer app.
            raise forms.ValidationError(self.error_messages["invalid_login"], code="invalid_login")
        return cleaned


class SendForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    phone = forms.CharField(label="Recipient's phone number", max_length=16)
    amount = forms.CharField(label="Amount (GHS)", max_length=20)
    note = forms.CharField(label="Note (optional)", max_length=100, required=False)


class CashOutForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    provider = forms.ChoiceField(label="Send to")
    account_number = forms.RegexField(
        label="Account or phone number at that provider",
        regex=r"^[0-9]{6,20}$",
        error_messages={"invalid": "Enter 6 to 20 digits."},
    )
    amount = forms.CharField(label="Amount (GHS)", max_length=20)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["provider"].choices = [
            (code, code.replace("-", " ").title()) for code in settings.PROVIDERS
        ]
