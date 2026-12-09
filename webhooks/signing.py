"""Signing and verifying webhooks with HMAC-SHA256 (Bit 11, ADR-0013).

Header we send:   Sika-Signature: t=1796790322,v1=5257a869e7ec...

    v1 = hex( HMAC-SHA256( key = endpoint secret, message = f"{t}.{raw body}" ) )

What the receiver learns by checking it:
- AUTHENTICITY: only someone who knows the secret (us, and the client) can
  produce the signature. An attacker posting fake "transfer completed"
  webhooks to the client's URL can't.
- INTEGRITY: change a single byte of the body and the signature no longer matches.
- FRESHNESS: the timestamp is signed too. A receiver refuses old ones, so a
  captured webhook can't be replayed days later.

Two details that matter:
- Sign the RAW BYTES. If the receiver re-encodes the JSON (key order,
  spaces) before checking, the signature won't match. Verify first, parse after.
- Compare with hmac.compare_digest, not ==. A normal comparison stops at the
  first differing character, and how long it takes leaks how much was right
  (a "timing attack"). compare_digest always takes the same time.
"""

import hashlib
import hmac
import time

HEADER = "Sika-Signature"
DEFAULT_TOLERANCE = 300  # seconds: how old a webhook may be


class InvalidSignature(Exception):
    pass


def compute(secret: str, timestamp: int, body: bytes) -> str:
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, timestamp: int | None = None) -> str:
    """The value of the Sika-Signature header for this body."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    return f"t={timestamp},v1={compute(secret, timestamp, body)}"


def verify(
    secret: str,
    header: str,
    body: bytes,
    *,
    tolerance: int = DEFAULT_TOLERANCE,
    now: float | None = None,
) -> int:
    """Check a signature header, as a receiver would. Returns the signed timestamp.

    Raises InvalidSignature if the header is malformed, too old (or from the
    future), or no v1 signature matches.
    """
    try:
        parts = [item.split("=", 1) for item in header.split(",")]
        timestamp = int(next(value for key, value in parts if key == "t"))
        candidates = [value for key, value in parts if key == "v1"]
    except (ValueError, StopIteration) as error:
        raise InvalidSignature("malformed signature header") from error
    now = time.time() if now is None else now
    if abs(now - timestamp) > tolerance:
        raise InvalidSignature("timestamp outside the tolerance window (possible replay)")
    expected = compute(secret, timestamp, body)
    # Several v1 values are allowed, so a secret can be rotated without downtime.
    if not any(hmac.compare_digest(expected, candidate) for candidate in candidates):
        raise InvalidSignature("no signature matches")
    return timestamp
