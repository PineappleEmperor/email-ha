"""Diagnostics for one account, with the token and the addresses redacted."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant

from .coordinator import EmailConfigEntry

TO_REDACT = {
    CONF_EMAIL,
    "token",
    "sender_email",
    "sender_name",
    "subject",
    "email_address",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EmailConfigEntry
) -> dict[str, Any]:
    """Return the entry's settings and the mailbox state, secrets redacted."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "entry_options": async_redact_data(dict(entry.options), TO_REDACT),
        "folder": coordinator.folder,
        "last_update_success": coordinator.last_update_success,
        "mailbox": {
            "unread_count": data.unread_count,
            "total_count": data.total_count,
            "folders": data.folders,
            "emails": async_redact_data(data.emails, TO_REDACT),
        },
    }
