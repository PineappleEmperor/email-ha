"""The integration's actions: search the mailbox, and change messages with modify access."""

from collections.abc import Awaitable, Callable, Coroutine
from http import HTTPStatus
from typing import Any

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import (
    async_get_device_and_config_entry_for_domain,
)
import probatio

from .api import ApiAuthError, ApiError, ApiNotFoundError
from .const import (
    ATTR_ADD_LABELS,
    ATTR_INCLUDE_ATTACHMENTS,
    ATTR_INCLUDE_FULL_BODY,
    ATTR_LABEL,
    ATTR_MAX_RESULTS,
    ATTR_MESSAGE_ID,
    ATTR_PAGE_TOKEN,
    ATTR_QUERY,
    ATTR_REMOVE_LABELS,
    DOMAIN,
    SERVICE_ARCHIVE,
    SERVICE_MARK_READ,
    SERVICE_MARK_UNREAD,
    SERVICE_MODIFY_LABELS,
    SERVICE_QUERY_EMAILS,
    SERVICE_TRASH,
)
from .coordinator import EmailConfigEntry, GmailCoordinator
from .parsing import parse_metadata, parse_raw

QUERY_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_DEVICE_ID): cv.string,
        probatio.Optional(ATTR_LABEL): cv.string,
        probatio.Optional(ATTR_QUERY, default=""): cv.string,
        probatio.Optional(ATTR_MAX_RESULTS, default=10): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=100)
        ),
        probatio.Optional(ATTR_INCLUDE_FULL_BODY, default=False): cv.boolean,
        probatio.Optional(ATTR_INCLUDE_ATTACHMENTS, default=False): cv.boolean,
        probatio.Optional(ATTR_MESSAGE_ID): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(ATTR_PAGE_TOKEN): cv.string,
    }
)
MESSAGES_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_DEVICE_ID): cv.string,
        probatio.Required(ATTR_MESSAGE_ID): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
    }
)
MODIFY_LABELS_SCHEMA = MESSAGES_SCHEMA.extend(
    {
        probatio.Optional(ATTR_ADD_LABELS, default=[]): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(ATTR_REMOVE_LABELS, default=[]): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
    }
)


def _coordinator(call: ServiceCall) -> GmailCoordinator:
    """Return the account the call names by device, or the only one loaded."""
    hass = call.hass
    if (device_id := call.data.get(ATTR_DEVICE_ID)) is None:
        loaded: list[EmailConfigEntry] = hass.config_entries.async_loaded_entries(
            DOMAIN
        )
        if len(loaded) != 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="account_required"
            )
        return loaded[0].runtime_data
    _, entry = async_get_device_and_config_entry_for_domain(
        hass, device_id, domain=DOMAIN
    )
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="account_not_loaded",
            translation_placeholders={"device_id": device_id},
        )
    coordinator: GmailCoordinator = entry.runtime_data
    return coordinator


def _label_id(coordinator: GmailCoordinator, name_or_id: str) -> str:
    """Resolve a label given by name or ID, or refuse the call."""
    if (label_id := coordinator.label_id_for(name_or_id)) is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="label_not_found",
            translation_placeholders={"label": name_or_id},
        )
    return label_id


async def _async_call_api[T](
    coordinator: GmailCoordinator, call: Callable[[], Awaitable[T]]
) -> T:
    """Run Gmail calls, turning their failures into the action's errors."""
    try:
        return await call()
    except ApiAuthError as err:
        coordinator.config_entry.async_start_reauth(coordinator.hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except (ApiError, ClientError, TimeoutError) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="api_error",
            translation_placeholders={"error": str(err)},
        ) from err


async def _async_query_emails(call: ServiceCall) -> dict[str, Any]:
    """Return a page of a Gmail search's matches, or the messages named by ID."""
    coordinator = _coordinator(call)
    full_body = call.data[ATTR_INCLUDE_FULL_BODY]
    attachments = call.data[ATTR_INCLUDE_ATTACHMENTS]
    gmail = coordinator.gmail

    async def _fetch(message_id: str) -> dict[str, Any]:
        if not (full_body or attachments):
            return parse_metadata(await gmail.get_message(message_id))
        return parse_raw(
            await gmail.get_message(message_id, fmt="raw"),
            include_full_body=full_body,
            include_attachments=attachments,
        )

    if (message_ids := call.data.get(ATTR_MESSAGE_ID)) is not None:
        if (
            call.data[ATTR_QUERY]
            or ATTR_LABEL in call.data
            or ATTR_PAGE_TOKEN in call.data
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="message_id_exclusive"
            )

        async def _by_id() -> list[dict[str, Any]]:
            emails = []
            for message_id in dict.fromkeys(message_ids):
                try:
                    emails.append(await _fetch(message_id))
                except ApiNotFoundError:
                    continue
                except ApiError as err:
                    # Gmail refuses an ID that cannot be a message's with a 400;
                    # like a deleted message, it has nothing to return.
                    if err.status != HTTPStatus.BAD_REQUEST:
                        raise
            return emails

        emails = await _async_call_api(coordinator, _by_id)
        return {"emails": emails, "next_page_token": None}

    label = call.data.get(ATTR_LABEL)
    label_ids = [_label_id(coordinator, label)] if label else None

    async def _query() -> tuple[list[dict[str, Any]], str | None]:
        ids, next_page = await gmail.list_messages(
            label_ids=label_ids,
            query=call.data[ATTR_QUERY],
            max_results=call.data[ATTR_MAX_RESULTS],
            page_token=call.data.get(ATTR_PAGE_TOKEN),
        )
        return [await _fetch(m["id"]) for m in ids], next_page

    emails, next_page = await _async_call_api(coordinator, _query)
    return {"emails": emails, "next_page_token": next_page}


def _modify_action(
    add: list[str], remove: list[str]
) -> Callable[[ServiceCall], Coroutine[Any, Any, None]]:
    """Build an action that adds and removes fixed labels on each message."""

    async def _action(call: ServiceCall) -> None:
        """Change the messages' labels."""
        coordinator = _writable(call)

        async def _modify() -> None:
            for message_id in call.data[ATTR_MESSAGE_ID]:
                await coordinator.gmail.modify_message(
                    message_id, add=add, remove=remove
                )

        await _async_call_api(coordinator, _modify)
        await coordinator.async_notify()

    return _action


def _writable(call: ServiceCall) -> GmailCoordinator:
    """Return the account the call names, refusing one signed in read-only."""
    coordinator = _coordinator(call)
    if not coordinator.can_modify:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="read_only_account"
        )
    return coordinator


async def _async_trash(call: ServiceCall) -> None:
    """Move the messages to the trash."""
    coordinator = _writable(call)

    async def _trash() -> None:
        for message_id in call.data[ATTR_MESSAGE_ID]:
            await coordinator.gmail.trash_message(message_id)

    await _async_call_api(coordinator, _trash)
    await coordinator.async_notify()


async def _async_modify_labels(call: ServiceCall) -> None:
    """Add and remove labels, given by name or ID, on the messages."""
    coordinator = _writable(call)
    add = [_label_id(coordinator, label) for label in call.data[ATTR_ADD_LABELS]]
    remove = [_label_id(coordinator, label) for label in call.data[ATTR_REMOVE_LABELS]]

    async def _modify() -> None:
        for message_id in call.data[ATTR_MESSAGE_ID]:
            await coordinator.gmail.modify_message(message_id, add=add, remove=remove)

    await _async_call_api(coordinator, _modify)
    await coordinator.async_notify()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's actions."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_QUERY_EMAILS,
        _async_query_emails,
        schema=QUERY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    for service, add, remove in (
        (SERVICE_MARK_READ, [], ["UNREAD"]),
        (SERVICE_MARK_UNREAD, ["UNREAD"], []),
        (SERVICE_ARCHIVE, [], ["INBOX"]),
    ):
        hass.services.async_register(
            DOMAIN, service, _modify_action(add, remove), schema=MESSAGES_SCHEMA
        )
    hass.services.async_register(
        DOMAIN, SERVICE_TRASH, _async_trash, schema=MESSAGES_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_MODIFY_LABELS, _async_modify_labels, schema=MODIFY_LABELS_SCHEMA
    )
