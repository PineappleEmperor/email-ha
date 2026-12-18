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

from custom_components.email_ha.const import (
    ACCESS_MODIFY,
    DOMAIN,
    SERVICE_ARCHIVE,
    SERVICE_MARK_READ,
    SERVICE_MARK_UNREAD,
    SERVICE_MODIFY_LABELS,
    SERVICE_QUERY_EMAILS,
    SERVICE_TRASH,
)

from .conftest import FakeGoogle, make_token


async def _query_page(
    hass: HomeAssistant, **data: Any
) -> tuple[list[dict[str, Any]], Any]:
    response = await hass.services.async_call(
        DOMAIN, SERVICE_QUERY_EMAILS, data, blocking=True, return_response=True
    )
    assert response is not None
    emails = response["emails"]
    assert isinstance(emails, list)
    found = [dict(email) for email in emails if isinstance(email, dict)]
    return found, response["next_page_token"]


async def _query(hass: HomeAssistant, **data: Any) -> list[dict[str, Any]]:
    emails, _ = await _query_page(hass, **data)
    return emails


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
async def test_query_pages(hass: HomeAssistant) -> None:
    """A search reads a page at a time, each response naming the next page."""
    emails, token = await _query_page(hass, max_results=2)
    assert [email["subject"] for email in emails] == ["Third", "Second"]
    assert token is not None
    emails, token = await _query_page(hass, max_results=2, page_token=token)
    assert [email["subject"] for email in emails] == ["First"]
    assert token is None


@pytest.mark.usefixtures("init_integration")
async def test_query_by_message_id(hass: HomeAssistant, google: FakeGoogle) -> None:
    """Message IDs return those messages in the order given, leaving out missing ones."""
    google.fail("GET messages/*", HTTPStatus.BAD_REQUEST, "invalidArgument")
    assert await _query(hass, message_id="not an id") == []
    google.fail("GET messages/*", HTTPStatus.INTERNAL_SERVER_ERROR)
    with pytest.raises(HomeAssistantError) as err:
        await _query(hass, message_id="m1")
    assert err.value.translation_key == "api_error"
    google.failures.clear()

    google.messages.pop("m2")
    emails, token = await _query_page(
        hass, message_id=["m1", "m2", "m3", "m1"], include_full_body=True
    )
    assert [email["message_id"] for email in emails] == ["m1", "m3"]
    assert emails[0]["body_text"] == "Body of First"
    assert token is None
    assert await _query(hass, message_id="m2") == []


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "data",
    [{"query": "invoice"}, {"label": "INBOX"}, {"page_token": "2"}],
)
async def test_query_message_id_alone(
    hass: HomeAssistant, data: dict[str, Any]
) -> None:
    """Message IDs cannot be combined with a search."""
    with pytest.raises(ServiceValidationError) as err:
        await _query(hass, message_id="m1", **data)
    assert err.value.translation_key == "message_id_exclusive"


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


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "service",
    [
        SERVICE_MARK_READ,
        SERVICE_MARK_UNREAD,
        SERVICE_ARCHIVE,
        SERVICE_TRASH,
        SERVICE_MODIFY_LABELS,
    ],
)
async def test_read_only_account_refuses_changes(
    hass: HomeAssistant, google: FakeGoogle, service: str
) -> None:
    """A read-only account changes nothing."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, service, {"message_id": "m3"}, blocking=True
        )
    assert err.value.translation_key == "read_only_account"
    assert google.messages["m3"]["labelIds"] == ["INBOX", "UNREAD"]


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("access", [ACCESS_MODIFY])
@pytest.mark.parametrize(
    ("service", "data", "labels"),
    [
        (SERVICE_MARK_READ, {}, ["INBOX"]),
        (SERVICE_MARK_UNREAD, {}, ["INBOX", "UNREAD"]),
        (SERVICE_ARCHIVE, {}, ["UNREAD"]),
        (SERVICE_TRASH, {}, ["TRASH"]),
        (
            SERVICE_MODIFY_LABELS,
            {"add_labels": "Receipts", "remove_labels": ["inbox"]},
            ["UNREAD", "Label_1"],
        ),
    ],
)
async def test_changes_with_modify_access(
    hass: HomeAssistant,
    google: FakeGoogle,
    service: str,
    data: dict[str, Any],
    labels: list[str],
) -> None:
    """Each action changes the messages it names."""
    await hass.services.async_call(
        DOMAIN, service, {"message_id": ["m3"], **data}, blocking=True
    )
    assert google.messages["m3"]["labelIds"] == labels


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("access", [ACCESS_MODIFY])
async def test_modify_unknown_label(hass: HomeAssistant) -> None:
    """Adding a label the account does not have is refused."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_MODIFY_LABELS,
            {"message_id": "m3", "add_labels": "Nope"},
            blocking=True,
        )
    assert err.value.translation_key == "label_not_found"


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("access", [ACCESS_MODIFY])
@pytest.mark.parametrize(
    ("service", "key"),
    [
        (SERVICE_MARK_READ, "POST messages/*/modify"),
        (SERVICE_TRASH, "POST messages/*/trash"),
        (SERVICE_MODIFY_LABELS, "POST messages/*/modify"),
    ],
)
async def test_change_api_error(
    hass: HomeAssistant, google: FakeGoogle, service: str, key: str
) -> None:
    """A Gmail failure fails the action."""
    google.fail(key, HTTPStatus.INTERNAL_SERVER_ERROR)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, service, {"message_id": "m3"}, blocking=True
        )
    assert err.value.translation_key == "api_error"
