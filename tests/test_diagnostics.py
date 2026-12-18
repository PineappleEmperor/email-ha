"""Tests for the diagnostics download."""

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

REDACTED = "**REDACTED**"


async def test_diagnostics_redacts_secrets(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """The download carries the notification and label state, secrets redacted."""
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    entry_data = diagnostics["entry_data"]
    for key in ("token", "email", "project_id", "webhook_id"):
        assert entry_data[key] == REDACTED, key
    assert entry_data["access"] == "read_only"
    assert entry_data["delivery"] == "pull"
    assert diagnostics["entry_options"] == {"label": "INBOX"}
    assert diagnostics["label"] == "INBOX"
    assert diagnostics["can_modify"] is False
    assert diagnostics["history_id"] == "103"
    assert diagnostics["watch_expiration"] is not None
    assert diagnostics["last_update_success"] is True
    mailbox = diagnostics["mailbox"]
    assert mailbox["unread_count"] == 2
    assert mailbox["total_count"] == 3
    assert mailbox["labels"] == ["INBOX", "Label_1", "SENT", "TRASH", "UNREAD"]
    newest = mailbox["emails"][0]
    assert newest["message_id"] == "m3"
    for key in ("subject", "sender_email", "sender_name", "snippet"):
        assert newest[key] == REDACTED, key
