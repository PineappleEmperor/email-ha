"""Tests for setting an account up, its notifications, and tearing it down."""

import asyncio
import base64
from collections.abc import Iterator
from datetime import timedelta
from http import HTTPStatus
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_WEBHOOK_ID, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.email_ha.api import resource_names
from custom_components.email_ha.const import (
    CONF_DELIVERY,
    CONF_HISTORY_ID,
    CONF_LABEL,
    DELIVERY_CLOUDHOOK,
    DELIVERY_PULL,
    DELIVERY_WEBHOOK,
    DOMAIN,
    EVENT_NEW_EMAIL,
)

from .conftest import EMAIL, PROJECT, TOKEN_URL, WEBHOOK_ID, FakeGoogle, make_token

TOPIC, SUBSCRIPTION = resource_names(EMAIL)
SUBSCRIPTION_PATH = f"projects/{PROJECT}/subscriptions/{SUBSCRIPTION}"


def _state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    key: str,
) -> str:
    """Return the state of one of the entry's sensors."""
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{key}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


def _reauth_flows(hass: HomeAssistant) -> list:
    return hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


def _notification(email: str = EMAIL, history_id: str = "999") -> dict:
    """Build the Pub/Sub message Gmail publishes."""
    data = json.dumps({"emailAddress": email, "historyId": history_id}).encode()
    return {"data": base64.b64encode(data).decode(), "messageId": "1"}


async def _settle(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let a notification's debounced refresh run."""
    for _ in range(5):
        await asyncio.sleep(0)
    freezer.tick(timedelta(seconds=3))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    if hass.config_entries.async_get_entry(entry.entry_id) is None:
        entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def events(hass: HomeAssistant) -> list[Event]:
    """Collect every new-email event."""
    collected: list[Event] = []
    hass.bus.async_listen(EVENT_NEW_EMAIL, collected.append)
    return collected


@pytest.fixture
def fake_cloud() -> Iterator[SimpleNamespace]:
    """Stand in for Home Assistant Cloud with an active subscription."""
    module = SimpleNamespace(
        async_active_subscription=lambda hass: True,
        async_get_or_create_cloudhook=AsyncMock(
            return_value="https://hooks.nabu.casa/abc"
        ),
        async_delete_cloudhook=AsyncMock(),
    )
    with patch.dict(sys.modules, {"homeassistant.components.cloud": module}):
        yield module


async def test_setup_creates_sensors(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    google: FakeGoogle,
    entity_registry: er.EntityRegistry,
) -> None:
    """A good token loads the entry, its sensors, the watch and a pull subscription."""
    assert init_integration.state is ConfigEntryState.LOADED
    assert _state(hass, entity_registry, init_integration, "unread_count") == "2"
    assert _state(hass, entity_registry, init_integration, "total_count") == "3"
    assert _state(hass, entity_registry, init_integration, "folders") == "5"
    assert _state(hass, entity_registry, init_integration, "last_email") == "Third"
    assert google.watches[0]["labelIds"] == ["INBOX"]
    assert google.watches[0]["topicName"] == f"projects/{PROJECT}/topics/{TOPIC}"
    assert google.subscriptions[SUBSCRIPTION_PATH]["pushConfig"] == {}
    assert google.bindings == [
        {
            "role": "roles/pubsub.publisher",
            "members": ["serviceAccount:gmail-api-push@system.gserviceaccount.com"],
        }
    ]
    assert init_integration.data[CONF_DELIVERY] == DELIVERY_PULL


@pytest.mark.usefixtures("credentials")
async def test_existing_resources_are_reused(
    hass: HomeAssistant, google: FakeGoogle, config_entry: MockConfigEntry
) -> None:
    """A topic, grant and subscription left from before are kept, not duplicated."""
    google.topics.add(f"projects/{PROJECT}/topics/{TOPIC}")
    google.subscriptions[SUBSCRIPTION_PATH] = {"pushConfig": {"pushEndpoint": "x"}}
    google.bindings = [
        {"role": "roles/pubsub.publisher", "members": ["user:someone@example.com"]}
    ]
    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert google.subscriptions[SUBSCRIPTION_PATH]["pushConfig"] == {}
    assert google.bindings[0]["members"] == [
        "user:someone@example.com",
        "serviceAccount:gmail-api-push@system.gserviceaccount.com",
    ]


@pytest.mark.usefixtures("credentials")
async def test_webhook_push(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    events: list[Event],
    freezer: FrozenDateTimeFactory,
) -> None:
    """With a public URL, Gmail pushes to a webhook, and new mail fires an event."""
    hass.config.external_url = "https://example.com"
    await _setup(hass, config_entry)
    assert config_entry.data[CONF_DELIVERY] == DELIVERY_WEBHOOK
    assert google.subscriptions[SUBSCRIPTION_PATH]["pushConfig"] == {
        "pushEndpoint": f"https://example.com/api/webhook/{WEBHOOK_ID}"
    }

    google.add_message("Fourth", sender="Bob <bob@example.com>")
    google.add_message("Sent one", labels=["SENT"])
    client = await hass_client_no_auth()
    resp = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={"message": _notification(), "subscription": SUBSCRIPTION_PATH},
    )
    assert resp.status == HTTPStatus.NO_CONTENT
    await _settle(hass, freezer)

    assert _state(hass, entity_registry, config_entry, "last_email") == "Fourth"
    assert _state(hass, entity_registry, config_entry, "unread_count") == "3"
    assert len(events) == 1
    assert events[0].data["subject"] == "Fourth"
    assert events[0].data["sender_email"] == "bob@example.com"
    assert events[0].data["email_address"] == EMAIL
    assert events[0].data["label"] == "INBOX"
    assert events[0].data["date"] == "2026-11-15T10:00:00+00:00"
    assert events[0].data["config_entry_id"] == config_entry.entry_id
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, config_entry.entry_id), config_entry.entry_id
    )
    assert device is not None
    assert events[0].data["device_id"] == device.id
    # Recorded, so the event leaves out the snippet and the label list.
    assert "snippet" not in events[0].data
    assert "label_ids" not in events[0].data

    entity_id = entity_registry.async_get_entity_id(
        "event", DOMAIN, f"{config_entry.entry_id}_new_email"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "new_email"
    assert state.attributes["subject"] == "Fourth"
    assert state.attributes["message_id"] == events[0].data["message_id"]
    assert state.attributes["label"] == "INBOX"


@pytest.mark.usefixtures("credentials")
@pytest.mark.parametrize(
    ("body", "status"),
    [
        (
            {"message": _notification(), "subscription": "projects/x/subscriptions/y"},
            204,
        ),
        (
            {
                "message": _notification("other@example.com"),
                "subscription": SUBSCRIPTION_PATH,
            },
            204,
        ),
        ({"message": {"data": "not base64!"}, "subscription": SUBSCRIPTION_PATH}, 204),
        (["not", "an", "object"], 204),
    ],
)
async def test_webhook_ignores_foreign_pushes(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    events: list[Event],
    freezer: FrozenDateTimeFactory,
    body: object,
    status: int,
) -> None:
    """A push for another subscription or account, or a malformed one, changes nothing."""
    hass.config.external_url = "https://example.com"
    await _setup(hass, config_entry)
    google.add_message("Fourth")
    client = await hass_client_no_auth()
    resp = await client.post(f"/api/webhook/{WEBHOOK_ID}", json=body)
    assert resp.status == status
    await _settle(hass, freezer)
    assert not events


@pytest.mark.usefixtures("credentials", "google")
async def test_webhook_rejects_non_json(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A body that is not JSON is refused."""
    hass.config.external_url = "https://example.com"
    await _setup(hass, config_entry)
    client = await hass_client_no_auth()
    resp = await client.post(f"/api/webhook/{WEBHOOK_ID}", data=b"{")
    assert resp.status == HTTPStatus.BAD_REQUEST


@pytest.mark.usefixtures("credentials", "fake_cloud")
async def test_cloudhook_push(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
) -> None:
    """With Home Assistant Cloud, Gmail pushes to a cloudhook."""
    hass.config.components.add("cloud")
    await _setup(hass, config_entry)
    assert config_entry.data[CONF_DELIVERY] == DELIVERY_CLOUDHOOK
    assert google.subscriptions[SUBSCRIPTION_PATH]["pushConfig"] == {
        "pushEndpoint": "https://hooks.nabu.casa/abc"
    }


@pytest.mark.usefixtures("credentials")
async def test_pull_delivery(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
    events: list[Event],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Without a public URL, notifications are pulled and acknowledged."""
    with patch("custom_components.email_ha.push.PULL_EMPTY_DELAY", 0):
        await _setup(hass, config_entry)
        google.add_message("Fourth")
        google.pull_queue.append(
            [
                {"ackId": "a1", "message": _notification()},
                {"ackId": "a2", "message": _notification("other@example.com")},
            ]
        )
        for _ in range(10):
            await asyncio.sleep(0)
        await _settle(hass, freezer)

    assert google.acked == ["a1", "a2"]
    assert [event.data["subject"] for event in events] == ["Fourth"]


@pytest.mark.usefixtures("credentials")
async def test_pull_retries_after_error(
    hass: HomeAssistant, google: FakeGoogle, config_entry: MockConfigEntry
) -> None:
    """A failed pull is retried."""
    google.fail("POST subscription:pull", HTTPStatus.SERVICE_UNAVAILABLE)
    with patch("custom_components.email_ha.push.PULL_RETRY_DELAYS", [0]):
        await _setup(hass, config_entry)
        for _ in range(10):
            await asyncio.sleep(0)
        google.failures.clear()
        google.pull_queue.append([{"ackId": "a1", "message": _notification()}])
        for _ in range(10):
            await asyncio.sleep(0)
    assert google.acked == ["a1"]
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("credentials")
async def test_pull_refused_starts_reauth(
    hass: HomeAssistant, google: FakeGoogle, config_entry: MockConfigEntry
) -> None:
    """Pub/Sub refusing the token asks the user to sign in again."""
    google.fail("POST subscription:pull", HTTPStatus.UNAUTHORIZED)
    await _setup(hass, config_entry)
    for _ in range(10):
        await asyncio.sleep(0)
    await hass.async_block_till_done()
    assert _reauth_flows(hass)


async def test_expired_history_skips_the_gap(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    google: FakeGoogle,
    events: list[Event],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A history point Gmail no longer keeps restarts history without a flood."""
    google.add_message("Fourth")
    google.oldest_history = 10_000
    await init_integration.runtime_data.async_notify()
    await _settle(hass, freezer)
    assert not events
    assert init_integration.runtime_data.history_id == str(google.history_id)


async def test_deleted_message_is_skipped(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    google: FakeGoogle,
    events: list[Event],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A message deleted before it could be read fires no event."""
    message_id = google.add_message("Gone")
    google.messages.pop(message_id)
    await init_integration.runtime_data.async_notify()
    await _settle(hass, freezer)
    assert not events


async def test_history_saved_on_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    google: FakeGoogle,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The history point is stored, so mail that arrives while stopped still fires."""
    google.add_message("Fourth")
    await init_integration.runtime_data.async_notify()
    await _settle(hass, freezer)
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.data[CONF_HISTORY_ID] == str(google.history_id)


@pytest.mark.usefixtures("credentials")
async def test_mail_while_stopped_fires_events(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    events: list[Event],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Mail that arrived after the stored history point fires once set up again."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, CONF_HISTORY_ID: str(google.history_id)},
    )
    google.add_message("While stopped")
    await _setup(hass, config_entry)
    await config_entry.runtime_data.async_notify()
    await _settle(hass, freezer)
    assert [event.data["subject"] for event in events] == ["While stopped"]
    # Fired during the first refresh, before the entities exist, it still names the
    # device, and the event entity receives it once set up.
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, config_entry.entry_id), config_entry.entry_id
    )
    assert device is not None
    assert events[0].data["device_id"] == device.id
    entity_id = entity_registry.async_get_entity_id(
        "event", DOMAIN, f"{config_entry.entry_id}_new_email"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["subject"] == "While stopped"


@pytest.mark.usefixtures("credentials")
async def test_catch_up_waits_for_start(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
    events: list[Event],
) -> None:
    """Mail found while Home Assistant starts is announced once every integration is up."""
    hass.set_state(CoreState.not_running)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, CONF_HISTORY_ID: str(google.history_id)},
    )
    google.add_message("While stopped")
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert not events

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert [event.data["subject"] for event in events] == ["While stopped"]


@pytest.mark.usefixtures("credentials", "google")
@pytest.mark.parametrize("token_expires_in", [-10])
async def test_transient_token_error_retries_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A server error refreshing the token retries setup and asks for no sign-in."""
    aioclient_mock.post(TOKEN_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not _reauth_flows(hass)


@pytest.mark.usefixtures("credentials", "google")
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
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_flows(hass)


@pytest.mark.usefixtures("credentials")
@pytest.mark.parametrize(
    ("key", "status", "reason", "state", "reauth"),
    [
        ("GET labels", 401, "authError", ConfigEntryState.SETUP_ERROR, True),
        ("GET labels", 403, "accessNotConfigured", ConfigEntryState.SETUP_RETRY, False),
        ("GET labels/*", 500, "backendError", ConfigEntryState.SETUP_RETRY, False),
        ("POST watch", 401, "authError", ConfigEntryState.SETUP_ERROR, True),
        ("POST watch", 500, "backendError", ConfigEntryState.SETUP_RETRY, False),
        ("PUT topic", 403, "SERVICE_DISABLED", ConfigEntryState.SETUP_RETRY, False),
    ],
)
async def test_setup_failures(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
    key: str,
    status: int,
    reason: str,
    state: ConfigEntryState,
    reauth: bool,
) -> None:
    """Refused tokens ask for a sign-in; anything else retries setup."""
    google.fail(key, status, reason)
    await _setup(hass, config_entry)
    assert config_entry.state is state
    assert bool(_reauth_flows(hass)) is reauth


async def test_watch_renewed_daily(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    google: FakeGoogle,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The watch is renewed every day, and a failed renewal waits for the next."""
    assert len(google.watches) == 1
    freezer.tick(timedelta(hours=24, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(google.watches) == 2

    google.fail("POST watch", HTTPStatus.INTERNAL_SERVER_ERROR)
    freezer.tick(timedelta(hours=24, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.LOADED
    assert not _reauth_flows(hass)

    google.fail("POST watch", HTTPStatus.UNAUTHORIZED)
    freezer.tick(timedelta(hours=24, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _reauth_flows(hass)


async def test_fallback_poll(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    google: FakeGoogle,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The slow poll picks up a change no notification announced."""
    google.messages["m2"]["labelIds"].remove("UNREAD")
    freezer.tick(timedelta(minutes=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state(hass, entity_registry, init_integration, "unread_count") == "1"

    google.fail("GET labels/*", HTTPStatus.INTERNAL_SERVER_ERROR)
    freezer.tick(timedelta(minutes=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        _state(hass, entity_registry, init_integration, "unread_count") == "unavailable"
    )


@pytest.mark.usefixtures("credentials")
async def test_missing_label_falls_back_to_inbox(
    hass: HomeAssistant, google: FakeGoogle, config_entry: MockConfigEntry
) -> None:
    """A label deleted since setup gives way to the inbox, so the entry still loads."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_LABEL: "Gone"})
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert google.watches[-1]["labelIds"] == ["INBOX"]


@pytest.mark.usefixtures("credentials")
async def test_label_by_name(
    hass: HomeAssistant, google: FakeGoogle, config_entry: MockConfigEntry
) -> None:
    """A label stored by name, as 1.x stored folders, resolves to its ID."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_LABEL: "receipts"}
    )
    await _setup(hass, config_entry)
    assert google.watches[-1]["labelIds"] == ["Label_1"]


@pytest.mark.usefixtures("credentials", "google")
async def test_migrate_from_imap(hass: HomeAssistant) -> None:
    """A 1.x entry becomes version 2, then asks for a sign-in to grant the new access."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=EMAIL,
        version=1,
        data={
            "auth_implementation": DOMAIN,
            "token": {**make_token(), "scope": "https://mail.google.com/"},
            CONF_EMAIL: EMAIL,
            "folder": "[Gmail]/Sent Mail",
            "scan_interval": 300,
        },
    )
    await _setup(hass, entry)

    assert entry.version == 2
    assert entry.options == {CONF_LABEL: "SENT"}
    assert "folder" not in entry.data
    assert "scan_interval" not in entry.data
    assert entry.data["access"] == "read_only"
    assert len(entry.data[CONF_WEBHOOK_ID]) == 64
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_flows(hass)


@pytest.mark.usefixtures("credentials", "google")
async def test_missing_pubsub_scope_asks_for_sign_in(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """A token without the Pub/Sub scope cannot run this version."""
    config_entry.add_to_hass(hass)
    token = {**config_entry.data["token"], "scope": "https://mail.google.com/"}
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "token": token}
    )
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_flows(hass)


async def test_unload(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Unloading the entry stops it cleanly."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.state is ConfigEntryState.NOT_LOADED


async def test_remove_cleans_up(
    hass: HomeAssistant, init_integration: MockConfigEntry, google: FakeGoogle
) -> None:
    """Removing the account stops the watch and deletes the Pub/Sub resources."""
    await hass.config_entries.async_remove(init_integration.entry_id)
    await hass.async_block_till_done()
    assert google.stops == 1
    assert google.deleted == [SUBSCRIPTION_PATH, f"projects/{PROJECT}/topics/{TOPIC}"]


async def test_remove_survives_google_errors(
    hass: HomeAssistant, init_integration: MockConfigEntry, google: FakeGoogle
) -> None:
    """Removing the account works when Google cannot be reached."""
    google.fail("POST stop", HTTPStatus.INTERNAL_SERVER_ERROR)
    await hass.config_entries.async_remove(init_integration.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(init_integration.entry_id) is None


@pytest.mark.usefixtures("credentials")
async def test_remove_deletes_cloudhook(
    hass: HomeAssistant,
    google: FakeGoogle,
    config_entry: MockConfigEntry,
    fake_cloud: SimpleNamespace,
) -> None:
    """Removing an account that used a cloudhook deletes it."""
    hass.config.components.add("cloud")
    await _setup(hass, config_entry)
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    fake_cloud.async_delete_cloudhook.assert_awaited_once_with(hass, WEBHOOK_ID)
    assert google.stops == 1


@pytest.mark.usefixtures("credentials", "google")
async def test_remove_unmigrated_entry(hass: HomeAssistant) -> None:
    """An entry that never named a project has nothing at Google to remove."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=EMAIL,
        version=2,
        data={"auth_implementation": DOMAIN, "token": make_token(), CONF_EMAIL: EMAIL},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    assert hass.config_entries.async_get_entry(entry.entry_id) is None
