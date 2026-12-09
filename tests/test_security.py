"""Tests for Bit 12: encrypted secrets, rate limiting, and the hash-chained audit log."""

import json
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from api.models import ApiClient
from security import audit
from security.crypto import DecryptionError, decrypt, encrypt
from security.models import AuditEvent
from security.ratelimit import hit
from tests.helpers import run_concurrently
from tests.test_api import make_http_client, send
from webhooks.models import WebhookEndpoint

KEY_A = Fernet.generate_key().decode()
KEY_B = Fernet.generate_key().decode()


def stored_secret(endpoint):
    with connection.cursor() as cursor:
        cursor.execute("SELECT secret FROM webhooks_webhookendpoint WHERE id = %s", [endpoint.pk])
        return cursor.fetchone()[0]


@pytest.fixture
def endpoint(db):
    client, _ = ApiClient.create_with_key("merchant")
    return WebhookEndpoint.objects.create(
        client=client, url="https://93.184.216.34/hook", secret="whsec_the_real_secret"
    )


# --- Encryption at rest ---------------------------------------------------------------------


@pytest.mark.django_db
def test_the_database_holds_only_ciphertext(endpoint):
    raw = stored_secret(endpoint)

    assert raw.startswith("fernet:")
    assert "whsec_the_real_secret" not in raw
    assert WebhookEndpoint.objects.get(pk=endpoint.pk).secret == "whsec_the_real_secret"


def test_encrypting_twice_gives_different_ciphertexts():
    assert encrypt("same") != encrypt("same")  # randomised: equal secrets don't look equal
    assert decrypt(encrypt("same")) == "same"


def test_altered_ciphertext_is_refused_not_misread():
    token = encrypt("whsec_x")
    altered = token[:-5] + ("A" if token[-5] != "A" else "B") + token[-4:]

    with pytest.raises(DecryptionError, match="altered"):
        decrypt(altered)


def test_plaintext_is_never_mistaken_for_ciphertext():
    with pytest.raises(DecryptionError, match="not encrypted"):
        decrypt("whsec_plain")


@pytest.mark.django_db
def test_without_the_key_a_stolen_backup_is_useless(endpoint, settings):
    settings.FIELD_ENCRYPTION_KEYS = [KEY_A]  # a different key than the one used to encrypt

    with pytest.raises(DecryptionError):
        WebhookEndpoint.objects.get(pk=endpoint.pk)


@pytest.mark.django_db
def test_key_rotation(settings):
    settings.FIELD_ENCRYPTION_KEYS = [KEY_A]
    client, _ = ApiClient.create_with_key("merchant")
    endpoint = WebhookEndpoint.objects.create(client=client, url="https://x.example", secret="s1")

    settings.FIELD_ENCRYPTION_KEYS = [KEY_B, KEY_A]  # 1. new key first, old key kept
    call_command("rotate_encryption_keys", stdout=None)  # 2. re-encrypt
    settings.FIELD_ENCRYPTION_KEYS = [KEY_B]  # 3. old key removed

    assert WebhookEndpoint.objects.get(pk=endpoint.pk).secret == "s1"
    assert AuditEvent.objects.filter(action="crypto.keys_rotated").exists()


# --- Rate limiting --------------------------------------------------------------------------


@pytest.fixture
def tight_limits(settings):
    settings.RATE_LIMITS = {"transfer_create": (3, 60), "default": (100, 60)}


def body(amount=100):
    return {
        "source": "wallet:ama",
        "destination": "wallet:kofi",
        "amount": amount,
        "currency": "GHS",
    }


@pytest.mark.django_db
def test_too_many_transfers_get_429_with_retry_after(tight_limits, ama_has_100):
    _, key = ApiClient.create_with_key("busy app")
    http = make_http_client(key)

    codes = [send(http, f"k{i}", body()).status_code for i in range(5)]

    assert codes == [201, 201, 201, 429, 429]
    refused = send(http, "k9", body())
    assert refused.json()["error"]["code"] == "throttled"
    assert 0 < int(refused["Retry-After"]) <= 60
    # Reading is a separate, larger budget: still allowed.
    assert http.get("/v1/accounts/wallet:ama").status_code == 200
    # Refused 3 times, audited once.
    assert AuditEvent.objects.filter(action="ratelimit.exceeded").count() == 1


@pytest.mark.django_db
def test_one_client_hitting_its_limit_does_not_affect_another(tight_limits, ama_has_100):
    _, noisy_key = ApiClient.create_with_key("noisy")
    _, quiet_key = ApiClient.create_with_key("quiet")
    noisy, quiet = make_http_client(noisy_key), make_http_client(quiet_key)
    for i in range(4):
        send(noisy, f"n{i}", body())

    assert send(quiet, "q1", body()).status_code == 201


@pytest.mark.django_db
def test_a_new_window_starts_from_zero():
    now = timezone.now().replace(second=10)
    for _ in range(5):
        hit("k", 60, now=now)

    assert hit("k", 60, now=now)[0] == 6
    assert hit("k", 60, now=now + timedelta(minutes=1))[0] == 1


@pytest.mark.django_db(transaction=True)
def test_simultaneous_requests_are_counted_exactly():
    now = timezone.now()

    counts = run_concurrently([lambda: hit("burst", 60, now=now)[0]] * 10)

    assert sorted(counts) == list(range(1, 11))  # no two requests saw the same count


# --- The audit log ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_events_form_an_intact_chain():
    first = audit.record("a.one", actor="cli")
    second = audit.record("a.two", actor="cli", target="x", ip="10.1.2.3", details={"n": 1})

    assert first.prev_hash == "0" * 64
    assert second.prev_hash == first.hash
    assert audit.verify_chain() == []


@pytest.mark.django_db
def test_the_application_cannot_edit_or_delete_audit_events():
    audit.record("a.one", actor="cli")

    for sql in ["UPDATE security_auditevent SET actor = 'x'", "DELETE FROM security_auditevent"]:
        with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql)


@pytest.mark.django_db
def test_tampering_by_someone_who_bypasses_the_trigger_is_detected():
    for i in range(4):
        audit.record("payout.needs_review", actor="recovery-job", target=f"transfer:{i}")
    events = list(AuditEvent.objects.order_by("id"))

    # A database administrator disables the trigger and "cleans up" history.
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE security_auditevent DISABLE TRIGGER auditevent_append_only")
        cursor.execute(
            "UPDATE security_auditevent SET target = 'transfer:other' WHERE id = %s", [events[1].pk]
        )
        cursor.execute("DELETE FROM security_auditevent WHERE id = %s", [events[2].pk])
        cursor.execute("ALTER TABLE security_auditevent ENABLE TRIGGER auditevent_append_only")

    problems = audit.verify_chain()

    assert f"event {events[1].pk}: contents changed after it was written" in problems
    assert f"event {events[3].pk}: previous link broken (an event was removed?)" in problems
    with pytest.raises(CommandError, match="NOT intact"):
        call_command("verify_audit_log", stdout=None, stderr=None)


@pytest.mark.django_db(transaction=True)
def test_concurrent_writers_keep_one_unbroken_chain():
    run_concurrently([lambda i=i: audit.record("e", actor=f"w{i}") for i in range(8)])

    assert AuditEvent.objects.count() == 8
    assert audit.verify_chain() == []


@pytest.mark.django_db
def test_failed_logins_are_audited_without_the_key():
    attempted_key = "sk_guessing_attempt_123"
    make_http_client(attempted_key).get("/v1/accounts/wallet:ama")

    event = AuditEvent.objects.get(action="auth.failed")
    assert (event.actor, event.ip, event.details) == (
        "anonymous",
        "127.0.0.1",
        {"reason": "unknown_key"},
    )
    assert "guessing" not in json.dumps([event.target, event.details])


@pytest.mark.django_db
def test_webhook_endpoint_changes_are_audited_without_the_secret(settings):
    settings.WEBHOOK_ALLOW_PRIVATE_HOSTS = False
    _, key = ApiClient.create_with_key("merchant")
    http = make_http_client(key)

    created = http.post(
        "/v1/webhook-endpoints", {"url": "https://93.184.216.34/hook"}, format="json"
    ).json()
    http.delete(f"/v1/webhook-endpoints/{created['id']}")

    actions = list(AuditEvent.objects.values_list("action", flat=True))
    assert actions == ["webhook_endpoint.created", "webhook_endpoint.disabled"]
    everything = json.dumps(list(AuditEvent.objects.values("details", "target")))
    assert created["secret"] not in everything


@pytest.mark.django_db
def test_old_rate_limit_windows_are_pruned():
    from security.models import RateLimitCounter
    from security.ratelimit import prune

    hit("client:1", 60, now=timezone.now() - timedelta(hours=2))
    hit("client:1", 60)

    assert prune() == 1
    assert RateLimitCounter.objects.count() == 1  # the current window stays
