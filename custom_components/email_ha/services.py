"""The integration's actions."""

from typing import Any

import aioimaplib
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
import probatio

from .const import (
    DEFAULT_FOLDER,
    DOMAIN,
    SERVICE_ATTR_CONFIG_ENTRY_ID,
    SERVICE_ATTR_FOLDER,
    SERVICE_ATTR_INCLUDE_ATTACHMENTS,
    SERVICE_ATTR_INCLUDE_FULL_BODY,
    SERVICE_ATTR_MAX_RESULTS,
    SERVICE_ATTR_SEARCH_CRITERIA,
    SERVICE_QUERY_EMAILS,
)
from .coordinator import EmailConfigEntry
from .imap_client import ImapAuthError, ImapClientError

QUERY_EMAILS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(SERVICE_ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Optional(SERVICE_ATTR_FOLDER, default=DEFAULT_FOLDER): cv.string,
        probatio.Optional(SERVICE_ATTR_SEARCH_CRITERIA, default="ALL"): cv.string,
        probatio.Optional(SERVICE_ATTR_MAX_RESULTS, default=50): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=200)
        ),
        probatio.Optional(SERVICE_ATTR_INCLUDE_FULL_BODY, default=False): cv.boolean,
        probatio.Optional(SERVICE_ATTR_INCLUDE_ATTACHMENTS, default=False): cv.boolean,
    }
)


def _resolve_entry(hass: HomeAssistant, entry_id: str | None) -> EmailConfigEntry:
    """Return the loaded entry the call names, or the only one there is."""
    if entry_id is None:
        loaded: list[EmailConfigEntry] = hass.config_entries.async_loaded_entries(
            DOMAIN
        )
        if len(loaded) != 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="account_required"
            )
        return loaded[0]
    entry: EmailConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is None
        or entry.domain != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="account_not_loaded",
            translation_placeholders={"entry_id": entry_id},
        )
    return entry


async def _async_query_emails(call: ServiceCall) -> dict[str, Any]:
    """Search a folder of one account and return the matches."""
    entry = _resolve_entry(call.hass, call.data.get(SERVICE_ATTR_CONFIG_ENTRY_ID))
    try:
        emails = await entry.runtime_data.async_query(
            call.data[SERVICE_ATTR_FOLDER],
            call.data[SERVICE_ATTR_SEARCH_CRITERIA],
            call.data[SERVICE_ATTR_MAX_RESULTS],
            include_full_body=call.data[SERVICE_ATTR_INCLUDE_FULL_BODY],
            include_attachments=call.data[SERVICE_ATTR_INCLUDE_ATTACHMENTS],
        )
    except ImapAuthError as err:
        entry.async_start_reauth(call.hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except (OSError, aioimaplib.AioImapException, ImapClientError) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="query_failed",
            translation_placeholders={"error": str(err)},
        ) from err
    return {"emails": emails}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's actions."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_QUERY_EMAILS,
        _async_query_emails,
        schema=QUERY_EMAILS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
