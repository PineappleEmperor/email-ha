"""Tests for the query_emails action."""

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.email_ha.const import DOMAIN, SERVICE_QUERY_EMAILS

from .conftest import FakeMailbox, make_token


async def _query(hass: HomeAssistant, **data: object) -> dict:
    response = await hass.services.async_call(
        DOMAIN, SERVICE_QUERY_EMAILS, data, blocking=True, return_response=True
    )
    assert response is not None
    return dict(response)


@pytest.mark.usefixtures("init_integration")
async def test_query_single_account(hass: HomeAssistant) -> None:
    """With one account the action needs no account named."""
    response = await _query(hass, max_results=2)
    subjects = [email["subject"] for email in response["emails"]]
    assert subjects == ["Third", "Second"]
    assert "body_text" not in response["emails"][0]


async def test_query_full_body(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The full body comes back when asked for."""
    response = await _query(
        hass, config_entry_id=init_integration.entry_id, include_full_body=True
    )
    assert response["emails"][0]["body_text"].startswith("Body of Third")


@pytest.mark.usefixtures("credentials", "mailbox")
async def test_query_needs_account_with_two(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """With two accounts the action must be told which."""
    second = MockConfigEntry(
        domain=DOMAIN,
        unique_id="other@example.com",
        data={**config_entry.data, "email": "other@example.com", "token": make_token()},
    )
    config_entry.add_to_hass(hass)
    second.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await _query(hass)
    assert err.value.translation_key == "account_required"


@pytest.mark.usefixtures("init_integration")
async def test_query_unknown_account(hass: HomeAssistant) -> None:
    """An entry ID that is not a loaded account is refused."""
    with pytest.raises(ServiceValidationError) as err:
        await _query(hass, config_entry_id="nope")
    assert err.value.translation_key == "account_not_loaded"


@pytest.mark.usefixtures("init_integration")
async def test_query_auth_failure_starts_reauth(
    hass: HomeAssistant, mailbox: FakeMailbox
) -> None:
    """Gmail refusing the token during a query asks for a sign-in."""
    mailbox.accept_tokens = set()
    with pytest.raises(HomeAssistantError) as err:
        await _query(hass)
    assert err.value.translation_key == "auth_failed"
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


@pytest.mark.usefixtures("init_integration")
async def test_query_unknown_folder(hass: HomeAssistant) -> None:
    """A folder Gmail does not have fails the action."""
    with pytest.raises(HomeAssistantError) as err:
        await _query(hass, folder="Nope")
    assert err.value.translation_key == "query_failed"
