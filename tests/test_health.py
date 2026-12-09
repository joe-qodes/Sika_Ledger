"""Tests for the /health/ endpoint.

These are the project's first tests. They prove three things:
1. the test setup can reach a real PostgreSQL database,
2. the endpoint reports success when the database is reachable,
3. the endpoint reports failure (503) when it is not.
"""

from unittest import mock

import pytest
from django.db import connection


@pytest.mark.django_db
def test_database_is_postgresql():
    # The ledger relies on PostgreSQL-specific behaviour (row locks,
    # constraints), so the tests must never silently run against SQLite.
    assert connection.vendor == "postgresql"


@pytest.mark.django_db
def test_health_ok_when_database_reachable(client):
    response = client.get("/health/")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


@pytest.mark.django_db
def test_health_returns_503_when_database_unreachable(client):
    # Simulate a database outage by making cursor() raise, the same error a
    # dropped connection would cause. This is a tiny example of fault injection.
    with mock.patch("ledger.views.connection.cursor", side_effect=Exception("connection refused")):
        response = client.get("/health/")

    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"
