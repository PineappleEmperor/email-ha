"""Tests for the config, reauth and options flows."""

from typing import Any

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow, entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.email_ha.const import DOMAIN

from .conftest import CLIENT_ID, EMAIL, TOKEN_URL, FakeMailbox

REDIRECT = "https://example.com/auth/external/callback"


async def _complete_oauth(
    hass: HomeAssistant,
    result: dict[str, Any],
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    access_token: str,
) -> dict[str, Any]:
    """Walk an external OAuth step to the token exchange and return the next result."""
    state = config_entry_oauth2_flow._encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": REDIRECT}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert result["url"].startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert f"client_id={CLIENT_ID}" in result["url"]
    assert "access_type=offline" in result["url"]
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": access_token,
            "refresh_token": "refresh-2",
            "expires_in": 3600,
            "token_type": "Bearer",
        },
    )
    return await hass.config_entries.flow.async_configure(result["flow_id"])


@pytest.mark.usefixtures("current_request_with_host", "credentials", "mailbox")
async def test_full_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The user enters an address, signs in, picks a folder and gets an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": " User@Example.com "}
    )
    result = await _complete_oauth(
        hass, result, hass_client_no_auth, aioclient_mock, "new-access"
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"folder": "INBOX"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == EMAIL
    assert entry.title == EMAIL
    assert entry.data["email"] == EMAIL
    assert entry.data["folder"] == "INBOX"
    assert entry.data["token"]["access_token"] == "new-access"
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("current_request_with_host")
async def test_missing_credentials(hass: HomeAssistant) -> None:
    """Without application credentials the flow stops with core's own reason."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"


@pytest.mark.usefixtures("current_request_with_host", "credentials")
async def test_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """The same address cannot be added twice."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("current_request_with_host", "credentials")
async def test_reauth_reloads_with_new_token(
    hass: HomeAssistant,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """After signing in again, the entry loads with the new token."""
    mailbox.accept_tokens = {"fresh-access"}
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR

    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await _complete_oauth(
        hass, result, hass_client_no_auth, aioclient_mock, "fresh-access"
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.unique_id == EMAIL
    assert config_entry.data["token"]["access_token"] == "fresh-access"
    assert config_entry.state is ConfigEntryState.LOADED
    assert mailbox.logins[-1] == (EMAIL, "fresh-access")


async def test_options_change_folder(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Choosing another folder in the options takes effect."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"folder": "[Gmail]/Sent Mail"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{init_integration.entry_id}_unread_count"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["folder"] == "[Gmail]/Sent Mail"
