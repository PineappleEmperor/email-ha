"""The integration's actions."""

from collections.abc import Awaitable, Callable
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

from .api import ApiAuthError, ApiError
from .const import (
    ATTR_INCLUDE_ATTACHMENTS,
    ATTR_INCLUDE_FULL_BODY,
    ATTR_LABEL,
    ATTR_MAX_RESULTS,
    ATTR_QUERY,
    DOMAIN,
    SERVICE_QUERY_EMAILS,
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
    """Search the mailbox with Gmail's search syntax and return the matches."""
    coordinator = _coordinator(call)
    label = call.data.get(ATTR_LABEL)
    label_ids = [_label_id(coordinator, label)] if label else None
    full_body = call.data[ATTR_INCLUDE_FULL_BODY]
    attachments = call.data[ATTR_INCLUDE_ATTACHMENTS]
    gmail = coordinator.gmail

    async def _query() -> list[dict[str, Any]]:
        ids = await gmail.list_messages(
            label_ids=label_ids,
            query=call.data[ATTR_QUERY],
            max_results=call.data[ATTR_MAX_RESULTS],
        )
        if not (full_body or attachments):
            return [parse_metadata(await gmail.get_message(m["id"])) for m in ids]
        return [
            parse_raw(
                await gmail.get_message(m["id"], fmt="raw"),
                include_full_body=full_body,
                include_attachments=attachments,
            )
            for m in ids
        ]

    return {"emails": await _async_call_api(coordinator, _query)}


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
