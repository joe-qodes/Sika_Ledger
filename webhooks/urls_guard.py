"""Refusing dangerous webhook URLs: protection against SSRF (Bit 11).

SSRF ("server-side request forgery"): our server makes HTTP requests to
URLs that CLIENTS choose. An attacker could register

    http://169.254.169.254/latest/meta-data/   (cloud credentials endpoint)
    http://localhost:5432/                      (our own database)
    http://10.0.0.7/admin                       (internal services)

and use our server to reach places they can't reach themselves. So:

- only https (plain http only when explicitly allowed, for development);
- the host name is RESOLVED, and every address it resolves to must be public;
- checked when the URL is registered AND before every delivery, because DNS
  can change in between ("DNS rebinding").
- redirects are never followed (a public URL could redirect to a private one).

Known limit: there's a short gap between our check and httpx's own DNS lookup.
Closing it fully means connecting to the checked IP address directly, or
sending webhooks through an egress proxy that enforces the same rules.
"""

import ipaddress
import socket
from urllib.parse import urlsplit

from django.conf import settings


class UnsafeWebhookUrl(Exception):
    pass


def check_webhook_url(url: str) -> None:
    """Raise UnsafeWebhookUrl unless we may send webhooks to this URL."""
    parts = urlsplit(url)
    allowed_schemes = {"https", "http"} if settings.WEBHOOK_ALLOW_HTTP else {"https"}
    if parts.scheme not in allowed_schemes:
        raise UnsafeWebhookUrl(f"scheme must be one of {sorted(allowed_schemes)}")
    if not parts.hostname:
        raise UnsafeWebhookUrl("URL has no host")
    if parts.username or parts.password:
        raise UnsafeWebhookUrl("credentials in the URL are not allowed")
    if settings.WEBHOOK_ALLOW_PRIVATE_HOSTS:
        return
    for address in _resolve(parts.hostname, parts.port or 443):
        if not address.is_global:  # private, loopback, link-local, reserved...
            raise UnsafeWebhookUrl(f"{parts.hostname} resolves to non-public address {address}")


def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as error:
        raise UnsafeWebhookUrl(f"cannot resolve {host}") from error
    return [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
