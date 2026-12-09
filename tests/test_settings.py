"""Tests for the environment-variable helpers in config/settings.py."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from config.settings import env, env_bool


def test_env_returns_value_when_set(monkeypatch):
    monkeypatch.setenv("SIKA_TEST_VAR", "hello")
    assert env("SIKA_TEST_VAR") == "hello"


def test_env_uses_default_when_missing(monkeypatch):
    monkeypatch.delenv("SIKA_TEST_VAR", raising=False)
    assert env("SIKA_TEST_VAR", "fallback") == "fallback"


def test_env_fails_loudly_when_required_value_missing(monkeypatch):
    # This is what protects production: with DEBUG off and no secret key,
    # the app refuses to start instead of running with an insecure default.
    monkeypatch.delenv("SIKA_TEST_VAR", raising=False)
    with pytest.raises(ImproperlyConfigured):
        env("SIKA_TEST_VAR")


@pytest.mark.parametrize(
    "raw,expected",
    [("true", True), ("1", True), ("YES", True), ("false", False), ("0", False), ("", False)],
)
def test_env_bool(monkeypatch, raw, expected):
    monkeypatch.setenv("SIKA_TEST_FLAG", raw)
    assert env_bool("SIKA_TEST_FLAG") is expected
