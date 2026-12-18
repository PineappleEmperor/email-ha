"""Tests for the diagnostics download."""

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator


async def test_diagnostics_redacts_secrets(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """The download carries the mailbox state with the token and addresses redacted."""
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    assert diagnostics["entry_data"]["token"] == "**REDACTED**"
    assert diagnostics["entry_data"]["email"] == "**REDACTED**"
    assert diagnostics["entry_data"]["folder"] == "INBOX"
    assert diagnostics["folder"] == "INBOX"
    assert diagnostics["last_update_success"] is True
    mailbox = diagnostics["mailbox"]
    assert mailbox["unread_count"] == 2
    assert mailbox["total_count"] == 3
    assert mailbox["emails"][0]["subject"] == "**REDACTED**"
    assert mailbox["emails"][0]["sender_email"] == "**REDACTED**"
    assert mailbox["emails"][0]["uid"] == "3"
