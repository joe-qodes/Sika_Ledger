"""Tests for Bit 13 observability: request ids, JSON logs, /metrics, verify_ledger."""

import json
import logging
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.test import Client

from api.models import ApiClient
from ledger.services import Line, post_entry
from messaging.models import OutboxMessage
from observability.context import new_request_id
from observability.logs import JsonFormatter, RequestIdFilter
from tests.test_api import make_http_client, send


@pytest.fixture
def metrics_token(settings):
    settings.METRICS_TOKEN = "test-metrics-token"
    return "test-metrics-token"


def scrape(token="test-metrics-token"):
    return Client().get("/metrics", HTTP_AUTHORIZATION=f"Bearer {token}")


def metric_lines(text, name):
    return [line for line in text.splitlines() if line.startswith(name)]


# --- Request ids ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_every_response_carries_a_request_id():
    response = Client().get("/health/")

    assert len(response["X-Request-ID"]) == 32


@pytest.mark.django_db
def test_a_callers_request_id_is_kept_if_it_is_safe():
    assert Client().get("/health/", HTTP_X_REQUEST_ID="mobile-app.42")["X-Request-ID"] == (
        "mobile-app.42"
    )


@pytest.mark.parametrize("unsafe", ['x"\n{"level":"FAKE"}', "a" * 65, "", "with space"])
def test_unsafe_request_ids_are_replaced(unsafe):
    assert new_request_id(unsafe) != unsafe  # never copied into our logs as-is


@pytest.mark.django_db
def test_the_request_id_travels_into_the_events_it_causes(ama_has_100):
    _, key = ApiClient.create_with_key("app")
    http = make_http_client(key)
    body = {"source": "wallet:ama", "destination": "wallet:kofi", "amount": 100, "currency": "GHS"}

    response = send(http, "k1", body)  # APIClient has no X-Request-ID: one is generated

    rid = response["X-Request-ID"]
    ids = {m.payload["request_id"] for m in OutboxMessage.objects.all()}
    assert ids == {rid}  # initiated, reserved, completed: all traceable to this request


# --- JSON logs --------------------------------------------------------------------------------


def test_json_log_lines_include_fields_and_the_request_id():
    from observability.context import request_id

    token = request_id.set("abc123")
    try:
        record = logging.makeLogRecord(
            {"name": "sika.request", "levelname": "INFO", "msg": "request", "status": 201}
        )
        RequestIdFilter().filter(record)
        line = json.loads(JsonFormatter().format(record))
    finally:
        request_id.reset(token)

    assert line["msg"] == "request"
    assert line["status"] == 201
    assert line["request_id"] == "abc123"


@pytest.mark.django_db
def test_each_request_is_logged_once_with_its_route(caplog):
    with caplog.at_level(logging.INFO, logger="sika.request"):
        Client().get("/v1/transfers/00000000-0000-0000-0000-000000000000")

    [record] = [r for r in caplog.records if r.name == "sika.request"]
    assert record.route == "v1/transfers/<uuid:transfer_id>"  # the pattern, not the path
    assert record.status == 401


# --- /metrics ---------------------------------------------------------------------------------


@pytest.mark.django_db
def test_metrics_require_the_token(metrics_token):
    assert Client().get("/metrics").status_code == 401
    assert scrape("wrong").status_code == 401
    assert scrape().status_code == 200


@pytest.mark.django_db
def test_http_metrics_use_route_patterns_not_raw_paths(metrics_token):
    for uuid in ("11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"):
        Client().get(f"/v1/transfers/{uuid}")

    text = scrape().content.decode()

    lines = metric_lines(text, "sika_http_requests_total{")
    assert any('route="v1/transfers/<uuid:transfer_id>"' in line for line in lines)
    assert "11111111" not in text  # one time series for every transfer id, not one per id


@pytest.mark.django_db
def test_business_metrics_come_from_the_database(metrics_token, ama_has_100):
    _, key = ApiClient.create_with_key("app")
    http = make_http_client(key)
    body = {"source": "wallet:ama", "destination": "wallet:kofi", "currency": "GHS"}
    send(http, "ok", body | {"amount": 100})
    send(http, "too-much", body | {"amount": 50_000})

    text = scrape().content.decode()

    assert 'sika_transfers_finished_total{state="completed"} 1.0' in text
    assert 'sika_transfers_finished_total{state="failed"} 1.0' in text
    assert "sika_outbox_unpublished 5.0" in text  # 3 + 2 events, no relay running
    assert "sika_suspense_balance_pesewas 0.0" in text


# --- verify_ledger ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_verify_ledger_passes_on_a_healthy_ledger(ama_has_100):
    out = StringIO()
    call_command("verify_ledger", stdout=out)
    assert "All invariants hold" in out.getvalue()


@pytest.mark.django_db
def test_verify_ledger_fails_when_a_cached_balance_is_wrong(ama_has_100):
    post_entry("cash in", [Line("settlement:agent-network", -100), Line("wallet:kofi", 100)])
    from django.db import connection

    with connection.cursor() as cursor:  # bypass every rule, as a bad manual fix might
        cursor.execute("ALTER TABLE ledger_account DISABLE TRIGGER account_balance_protected")
        cursor.execute("UPDATE ledger_account SET balance = balance + 1 WHERE code = 'wallet:kofi'")
        cursor.execute("ALTER TABLE ledger_account ENABLE TRIGGER account_balance_protected")

    with pytest.raises(CommandError, match="invariant"):
        call_command("verify_ledger", stdout=StringIO(), stderr=StringIO())
