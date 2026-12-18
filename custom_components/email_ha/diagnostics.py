"""Diagnostics for one account, with the token, the addresses and the mail redacted."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant

from .const import CONF_PROJECT_ID
from .coordinator import EmailConfigEntry

TO_REDACT = {
    CONF_EMAIL,
    CONF_PROJECT_ID,
    CONF_WEBHOOK_ID,
    "token",
    "email_address",
    "sender_email",
    "sender_name",
    "snippet",
    "subject",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EmailConfigEntry
) -> dict[str, Any]:
    """Return the entry's settings, the notification state and the label's state."""
    coordinator = entry.runtime_data
    data = coordinator.data
    expiration = coordinator.watch_expiration
    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "entry_options": dict(entry.options),
        "label": coordinator.label_id,
        "can_modify": coordinator.can_modify,
        "history_id": coordinator.history_id,
        "watch_expiration": expiration.isoformat() if expiration else None,
        "last_update_success": coordinator.last_update_success,
        "mailbox": {
            "unread_count": data.unread_count,
            "total_count": data.total_count,
            "labels": sorted(data.labels),
            "emails": async_redact_data(data.emails, TO_REDACT),
        },
    }
