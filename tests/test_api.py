"""Unit tests for the Google REST clients, against the fake Google."""

from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest

from custom_components.email_ha.api import (
    ApiAuthError,
    ApiConflictError,
    ApiDisabledError,
    ApiError,
    ApiNotFoundError,
    GmailClient,
    _error,
)

from .conftest import FakeGoogle


async def _token() -> str:
    return "token"


@pytest.mark.parametrize(
    ("status", "body", "kind", "reason"),
    [
        (
            401,
            {"error": {"status": "UNAUTHENTICATED"}},
            ApiAuthError,
            "UNAUTHENTICATED",
        ),
        (
            403,
            {"error": {"details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}},
            ApiAuthError,
            "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
        ),
        (
            403,
            {"error": {"errors": [{"reason": "accessNotConfigured"}]}},
            ApiDisabledError,
            "accessNotConfigured",
        ),
        (404, {}, ApiNotFoundError, "unknown"),
        (
            409,
            {"error": {"status": "ALREADY_EXISTS"}},
            ApiConflictError,
            "ALREADY_EXISTS",
        ),
        (500, "not json", ApiError, "unknown"),
        (500, {"error": "a string"}, ApiError, "unknown"),
    ],
)
def test_error_kinds(status: int, body: object, kind: type, reason: str) -> None:
    """Google's error bodies map to the error the caller acts on."""
    error = _error(status, body)
    assert type(error) is kind
    assert error.status == status
    assert error.reason == reason


async def test_history_pages(hass: HomeAssistant, google: FakeGoogle) -> None:
    """Every page of history is read, and the latest history ID returned."""
    google.add_message("Fourth")
    google.add_message("Fifth")
    pages = iter(
        [
            {"history": google.history[:1], "nextPageToken": "p2", "historyId": "104"},
            {"history": google.history[1:], "historyId": "105"},
        ]
    )
    original = google._gmail

    def paged(method: str, path: str, query: object, body: object) -> object:
        if path == "history":
            return next(pages)
        return original(method, path, query, body)

    client = GmailClient(async_get_clientsession(hass), _token)
    with patch.object(google, "_gmail", paged):
        records, latest = await client.list_history("103", "INBOX")
    assert [r["id"] for r in records] == ["104", "105"]
    assert latest == "105"
