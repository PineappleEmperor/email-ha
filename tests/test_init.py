"""Tests for setting the integration up, its IDLE loop, and tearing it down."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.email_ha.const import EVENT_NEW_EMAIL

from .conftest import EMAIL, TOKEN_URL, FakeMailbox, make_message, make_token


def _state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    key: str,
) -> str:
    """Return the state of one of the entry's sensors."""
    entity_id = entity_registry.async_get_entity_id(
        "sensor", "email_ha", f"{entry.entry_id}_{key}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def _let_idle_run() -> None:
    """Give the IDLE task a few turns of the loop."""
    for _ in range(20):
        await asyncio.sleep(0)


def _reauth_flows(hass: HomeAssistant) -> list:
    return hass.config_entries.flow.async_progress_by_handler(
        "email_ha", match_context={"source": SOURCE_REAUTH}
    )


async def test_setup_creates_sensors(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A good token and mailbox load the entry and its four sensors."""
    assert init_integration.state is ConfigEntryState.LOADED
    assert _state(hass, entity_registry, init_integration, "unread_count") == "2"
    assert _state(hass, entity_registry, init_integration, "total_count") == "3"
    assert _state(hass, entity_registry, init_integration, "folders") == "2"
    assert _state(hass, entity_registry, init_integration, "last_email") == "Third"


@pytest.mark.usefixtures("credentials")
async def test_long_subject_is_cut(
    hass: HomeAssistant,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A subject longer than a state may be is cut to 255 characters."""
    mailbox.messages["4"] = make_message("x" * 300)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, entity_registry, config_entry, "last_email") == "x" * 255


@pytest.mark.usefixtures("credentials")
async def test_empty_folder(
    hass: HomeAssistant,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An empty folder reads unknown for the last email."""
    mailbox.messages.clear()
    mailbox.unseen = 0
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, entity_registry, config_entry, "last_email") == "unknown"
    assert _state(hass, entity_registry, config_entry, "total_count") == "0"


@pytest.mark.usefixtures("credentials", "mailbox")
@pytest.mark.parametrize("token_expires_in", [-10])
async def test_transient_token_error_retries_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A server error refreshing the token retries setup and asks for no sign-in."""
    aioclient_mock.post(TOKEN_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not _reauth_flows(hass)


@pytest.mark.usefixtures("credentials", "mailbox")
@pytest.mark.parametrize("token_expires_in", [-10])
async def test_revoked_token_starts_reauth(
    hass: HomeAssistant,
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
    assert _reauth_flows(hass)


@pytest.mark.usefixtures("credentials")
@pytest.mark.parametrize("token_expires_in", [300])
async def test_short_lived_token_is_refreshed(
    hass: HomeAssistant,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A token about to expire is refreshed before IMAP signs in with it."""
    aioclient_mock.post(
        TOKEN_URL,
        json={"access_token": "access-2", "expires_in": 3600, "token_type": "Bearer"},
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert mailbox.logins[0] == (EMAIL, "access-2")
    assert config_entry.data["token"]["access_token"] == "access-2"


@pytest.mark.usefixtures("credentials")
async def test_imap_refusal_starts_reauth(
    hass: HomeAssistant, mailbox: FakeMailbox, config_entry: MockConfigEntry
) -> None:
    """Gmail refusing the token at login asks the user to sign in again."""
    mailbox.accept_tokens = set()
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_flows(hass)


@pytest.mark.usefixtures("credentials")
async def test_connection_error_retries_setup(
    hass: HomeAssistant, mailbox: FakeMailbox, config_entry: MockConfigEntry
) -> None:
    """Gmail being unreachable retries setup."""
    mailbox.fail_connect = OSError("unreachable")
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_idle_push_updates_sensors(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mailbox: FakeMailbox,
    entity_registry: er.EntityRegistry,
) -> None:
    """A message arriving during IDLE updates the sensors and fires the event."""
    events: list[Event] = []
    hass.bus.async_listen(EVENT_NEW_EMAIL, events.append)
    await _let_idle_run()

    mailbox.messages["4"] = make_message("Fourth")
    mailbox.unseen = 3
    mailbox.push.set()
    await _let_idle_run()
    await hass.async_block_till_done()

    assert _state(hass, entity_registry, init_integration, "last_email") == "Fourth"
    assert _state(hass, entity_registry, init_integration, "unread_count") == "3"
    assert len(events) == 1
    assert events[0].data["subject"] == "Fourth"
    assert events[0].data["email_address"] == EMAIL
    assert events[0].data["folder"] == "INBOX"


@pytest.mark.usefixtures("init_integration")
async def test_idle_reconnects_after_drop(mailbox: FakeMailbox) -> None:
    """A dropped IDLE connection reconnects."""
    await _let_idle_run()
    logins = len(mailbox.logins)
    with patch("custom_components.email_ha.coordinator.IDLE_RECONNECT_DELAYS", [0]):
        mailbox.fail_push = OSError("connection reset")
        mailbox.push.set()
        await _let_idle_run()
    assert len(mailbox.logins) > logins


@pytest.mark.usefixtures("init_integration")
async def test_idle_refusal_starts_reauth(
    hass: HomeAssistant, mailbox: FakeMailbox
) -> None:
    """Gmail refusing the token when IDLE reconnects asks the user to sign in again."""
    await _let_idle_run()
    with patch("custom_components.email_ha.coordinator.IDLE_RECONNECT_DELAYS", [0]):
        mailbox.accept_tokens = set()
        mailbox.fail_push = OSError("connection reset")
        mailbox.push.set()
        await _let_idle_run()
        await hass.async_block_till_done()
    assert _reauth_flows(hass)


async def test_fallback_poll(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mailbox: FakeMailbox,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The slow poll picks up a change IDLE missed."""
    mailbox.unseen = 0
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state(hass, entity_registry, init_integration, "unread_count") == "0"


async def test_fallback_poll_failure_marks_unavailable(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mailbox: FakeMailbox,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed poll takes the sensors unavailable."""
    mailbox.fail_connect = OSError("unreachable")
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        _state(hass, entity_registry, init_integration, "unread_count") == "unavailable"
    )


async def test_unload(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Unloading the entry stops it cleanly."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("credentials")
async def test_two_accounts_load(
    hass: HomeAssistant, mailbox: FakeMailbox, config_entry: MockConfigEntry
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
