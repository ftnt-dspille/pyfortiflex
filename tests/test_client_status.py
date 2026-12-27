"""Body-level status handling and credential names in the client (requests.post stubbed)."""

from __future__ import annotations

import pytest
import requests

from pyfortiflex import FlexError, FortiFlexClient, credentials_from_env


class Resp:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body
        self.text = str(body)
        self.content = b"x"

    def json(self):
        return self._body


@pytest.fixture
def queue(monkeypatch):
    replies: list[Resp] = []

    def post(url, **kw):
        if "oauth/token" in url:
            return Resp(200, {"access_token": "AT"})
        return replies.pop(0)

    monkeypatch.setattr(requests, "post", post)
    return replies


def test_body_status_error_raises_even_on_http_200(queue):
    """FortiFlex reports application errors as HTTP 200 with a non-zero status."""
    queue.append(Resp(200, {"status": -3, "message": "Unauthorized"}))
    with pytest.raises(FlexError, match="returned status -3: Unauthorized"):
        FortiFlexClient("id", "pw").entitlements(config_id=1)


def test_body_status_zero_is_success(queue):
    queue.append(Resp(200, {"status": 0, "programs": [{"serialNumber": "P1"}]}))
    assert FortiFlexClient("id", "pw").programs() == [{"serialNumber": "P1"}]


def test_envelope_without_status_is_not_an_error(queue):
    queue.append(Resp(200, {"configs": [{"id": 1}]}))
    assert FortiFlexClient("id", "pw").configs("P1") == [{"id": 1}]


def test_credentials_prefer_fortiflex_user_then_legacy_names(monkeypatch):
    for var in ("FORTIFLEX_USER", "FORTIFLEX_PASS", "FORTIFLEX_API_ID", "FORTIFLEX_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    assert credentials_from_env() is None
    monkeypatch.setenv("FORTIFLEX_API_ID", "legacy-id")
    assert credentials_from_env() is None  # both halves are needed
    monkeypatch.setenv("FORTIFLEX_PASSWORD", "legacy-pw")
    assert credentials_from_env() == ("legacy-id", "legacy-pw")
    monkeypatch.setenv("FORTIFLEX_USER", "user-id")
    monkeypatch.setenv("FORTIFLEX_PASS", "user-pw")
    assert credentials_from_env() == ("user-id", "user-pw")
