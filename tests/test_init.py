"""Tests for setting the integration up and tearing it down."""

from http import HTTPStatus

import pytest

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from .conftest import EMAIL, TOKEN_URL, FakeMailbox, make_token


def _unique(entry: MockConfigEntry, key: str) -> str:
    return f"{entry.entry_id}_{key}"


async def test_setup_creates_sensors(
    hass: HomeAssistant, init_integration: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    """A good token and mailbox load the entry and its four sensors."""
    assert init_integration.state is ConfigEntryState.LOADED
    unread = entity_registry.async_get_entity_id(
        "sensor", "email_ha", _unique(init_integration, "unread_count")
    )
    assert unread is not None
    state = hass.states.get(unread)
    assert state is not None
    assert state.state == "2"
    last = entity_registry.async_get_entity_id(
        "sensor", "email_ha", _unique(init_integration, "last_email")
    )
    assert last is not None
    last_state = hass.states.get(last)
    assert last_state is not None
    assert last_state.state == "Third"


@pytest.mark.parametrize("token_expires_in", [-10])
async def test_transient_token_error_retries_setup(
    hass: HomeAssistant,
    credentials: None,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A server error refreshing the token retries setup and asks for no sign-in."""
    aioclient_mock.post(TOKEN_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress_by_handler(
        "email_ha", match_context={"source": SOURCE_REAUTH}
    )


@pytest.mark.parametrize("token_expires_in", [-10])
async def test_revoked_token_starts_reauth(
    hass: HomeAssistant,
    credentials: None,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A refresh token Google refuses asks the user to sign in again."""
    aioclient_mock.post(
        TOKEN_URL, status=HTTPStatus.BAD_REQUEST, json={"error": "invalid_grant"}
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.config_entries.flow.async_progress_by_handler(
        "email_ha", match_context={"source": SOURCE_REAUTH}
    )


async def test_imap_refusal_starts_reauth(
    hass: HomeAssistant,
    credentials: None,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
) -> None:
    """Gmail refusing the token at login asks the user to sign in again."""
    mailbox.accept_tokens = set()
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.config_entries.flow.async_progress_by_handler(
        "email_ha", match_context={"source": SOURCE_REAUTH}
    )


async def test_connection_error_retries_setup(
    hass: HomeAssistant,
    credentials: None,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
) -> None:
    """Gmail being unreachable retries setup."""
    mailbox.fail_connect = OSError("unreachable")
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Unloading the entry stops it cleanly."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.NOT_LOADED


async def test_two_accounts_load(
    hass: HomeAssistant, credentials: None, mailbox: FakeMailbox, config_entry: MockConfigEntry
) -> None:
    """Two accounts set up side by side."""
    second = MockConfigEntry(
        domain="email_ha",
        title="other@example.com",
        unique_id="other@example.com",
        data={**config_entry.data, "email": "other@example.com", "token": make_token()},
    )
    config_entry.add_to_hass(hass)
    second.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert second.state is ConfigEntryState.LOADED
    assert {login[0] for login in mailbox.logins} == {EMAIL, "other@example.com"}
