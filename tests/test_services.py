"""Tests for the query and message actions."""

from http import HTTPStatus
from typing import Any

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.email_ha.const import DOMAIN, SERVICE_QUERY_EMAILS

from .conftest import FakeGoogle, make_token


async def _query(hass: HomeAssistant, **data: Any) -> list[dict[str, Any]]:
    response = await hass.services.async_call(
        DOMAIN, SERVICE_QUERY_EMAILS, data, blocking=True, return_response=True
    )
    assert response is not None
    emails = response["emails"]
    assert isinstance(emails, list)
    return [dict(email) for email in emails if isinstance(email, dict)]


def _device_id(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    assert device is not None
    return device.id


@pytest.mark.usefixtures("init_integration")
async def test_query_metadata(hass: HomeAssistant) -> None:
    """With one account the action needs no account, and returns metadata."""
    emails = await _query(hass)
    assert [email["subject"] for email in emails] == ["Third", "Second", "First"]
    assert emails[0]["message_id"] == "m3"
    assert emails[0]["thread_id"] == "tm3"
    assert emails[0]["sender_email"] == "alice@example.com"
    assert emails[0]["label_ids"] == ["INBOX", "UNREAD"]
    assert "body_text" not in emails[0]


@pytest.mark.usefixtures("init_integration")
async def test_query_search_label(hass: HomeAssistant, google: FakeGoogle) -> None:
    """The search and the label, by name, narrow the results."""
    google.add_message("Invoice 42", labels=["Label_1"])
    assert [e["subject"] for e in await _query(hass, query="invoice")] == ["Invoice 42"]
    assert [e["subject"] for e in await _query(hass, label="receipts")] == [
        "Invoice 42"
    ]
    assert await _query(hass, query="nothing like this") == []


@pytest.mark.usefixtures("init_integration")
async def test_query_full_message(hass: HomeAssistant) -> None:
    """The body and attachments come from the raw message when asked for."""
    emails = await _query(
        hass, max_results=1, include_full_body=True, include_attachments=True
    )
    assert emails[0]["message_id"] == "m3"
    assert emails[0]["body_text"] == "Body of Third"
    assert emails[0]["attachments"] == []
    assert emails[0]["label_ids"] == ["INBOX", "UNREAD"]


@pytest.mark.usefixtures("init_integration")
async def test_query_unknown_label(hass: HomeAssistant) -> None:
    """A label the account does not have is refused."""
    with pytest.raises(ServiceValidationError) as err:
        await _query(hass, label="Nope")
    assert err.value.translation_key == "label_not_found"


@pytest.mark.usefixtures("credentials", "google")
async def test_two_accounts_need_a_device(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """With two accounts the action must be told which, by device."""
    second = MockConfigEntry(
        domain=DOMAIN,
        unique_id="other@example.com",
        version=2,
        data={
            **config_entry.data,
            CONF_EMAIL: "other@example.com",
            "token": make_token(),
        },
        options=dict(config_entry.options),
    )
    config_entry.add_to_hass(hass)
    second.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await _query(hass)
    assert err.value.translation_key == "account_required"
    assert await _query(hass, device_id=_device_id(hass, second), max_results=1)


@pytest.mark.usefixtures("init_integration")
async def test_unknown_device(hass: HomeAssistant) -> None:
    """A device that is not a loaded account is refused."""
    with pytest.raises(ServiceValidationError) as err:
        await _query(hass, device_id="nope")
    assert err.value.translation_key == "account_not_loaded"


@pytest.mark.usefixtures("init_integration")
async def test_query_refused_token_starts_reauth(
    hass: HomeAssistant, google: FakeGoogle
) -> None:
    """Google refusing the token during a query asks for a sign-in."""
    google.fail("GET messages", HTTPStatus.UNAUTHORIZED)
    with pytest.raises(HomeAssistantError) as err:
        await _query(hass)
    assert err.value.translation_key == "auth_failed"
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


@pytest.mark.usefixtures("init_integration")
async def test_query_api_error(hass: HomeAssistant, google: FakeGoogle) -> None:
    """A Gmail failure fails the action."""
    google.fail("GET messages", HTTPStatus.INTERNAL_SERVER_ERROR)
    with pytest.raises(HomeAssistantError) as err:
        await _query(hass)
    assert err.value.translation_key == "api_error"
