"""API key authentication: `Authorization: Bearer sk_...`."""

from rest_framework import authentication, exceptions

from .models import ApiClient, hash_api_key


class ApiKeyAuthentication(authentication.BaseAuthentication):
    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        scheme, _, raw_key = header.partition(" ")
        if scheme != "Bearer" or not raw_key:
            return None  # no credentials: DRF answers 401 via the permission check

        # Look the key up by its hash. The raw key is never stored, so a leaked
        # database doesn't reveal usable keys.
        try:
            client = ApiClient.objects.get(key_hash=hash_api_key(raw_key.strip()))
        except ApiClient.DoesNotExist:
            _audit_failure(request, "unknown_key")
            raise exceptions.AuthenticationFailed("invalid API key") from None
        if not client.is_active:
            _audit_failure(request, "disabled_key", client)
            raise exceptions.AuthenticationFailed("API key is disabled")
        return (client, None)

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) and tell the client which scheme to use.
        return "Bearer"


def _audit_failure(request, reason: str, client=None) -> None:
    """Record a failed login (Bit 12). Never record the key itself, not even part of it."""
    from security.audit import client_ip, record

    record(
        "auth.failed",
        actor=f"api_client:{client.pk}" if client else "anonymous",
        target=request.path,
        ip=client_ip(request),
        details={"reason": reason},
    )
