"""Tests for the config, reauth, reconfigure and options flows."""

from http import HTTPStatus
from typing import Any

from aiohttp import ClientConnectionError
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.email_ha.const import (
    ACCESS_MODIFY,
    ACCESS_READ_ONLY,
    CONF_ACCESS,
    CONF_LABEL,
    CONF_PROJECT_ID,
    DOMAIN,
)

from .conftest import CLIENT_ID, EMAIL, PROJECT, TOKEN_URL, FakeGoogle, make_token

REDIRECT = "https://example.com/auth/external/callback"
PUBSUB_SCOPE = "https://www.googleapis.com/auth/pubsub"


async def _sign_in(
    hass: HomeAssistant,
    result: Any,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    access: str = ACCESS_READ_ONLY,
) -> Any:
    """Submit the access level, walk Google's sign-in, and return the next step."""
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ACCESS: access}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    url: str = result["url"]
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert f"client_id={CLIENT_ID}" in url
    assert "access_type=offline" in url
    assert PUBSUB_SCOPE in url
    gmail_scope = "gmail.modify" if access == ACCESS_MODIFY else "gmail.readonly"
    assert gmail_scope in url
    state = config_entry_oauth2_flow._encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": REDIRECT}
    )
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == HTTPStatus.OK
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": "new-access",
            "refresh_token": "refresh-2",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": f"https://www.googleapis.com/auth/{gmail_scope} "
            "https://www.googleapis.com/auth/pubsub",
        },
    )
    return await hass.config_entries.flow.async_configure(result["flow_id"])


async def _project(hass: HomeAssistant, result: Any, label: str = "INBOX") -> Any:
    """Submit the project step."""
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PROJECT_ID: f" {PROJECT} ", CONF_LABEL: label}
    )


@pytest.mark.usefixtures("current_request_with_host", "credentials")
async def test_full_flow(
    hass: HomeAssistant,
    google: FakeGoogle,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Choose access, sign in, name the project and label, and get a working entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await _sign_in(
        hass, result, hass_client_no_auth, aioclient_mock, ACCESS_MODIFY
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "project"
    assert result["description_placeholders"] == {"email": EMAIL}

    result = await _project(hass, result, "Label_1")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == EMAIL
    assert entry.title == EMAIL
    assert entry.version == 2
    assert entry.data[CONF_EMAIL] == EMAIL
    assert entry.data[CONF_ACCESS] == ACCESS_MODIFY
    assert entry.data[CONF_PROJECT_ID] == PROJECT
    assert len(entry.data[CONF_WEBHOOK_ID]) == 64
    assert entry.data["token"]["access_token"] == "new-access"
    assert entry.options == {CONF_LABEL: "Label_1"}
    assert entry.state is ConfigEntryState.LOADED
    assert google.watches[0]["labelIds"] == ["Label_1"]


@pytest.mark.usefixtures("current_request_with_host")
async def test_missing_credentials(hass: HomeAssistant) -> None:
    """Without application credentials the flow stops with core's own reason."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"


@pytest.mark.usefixtures("current_request_with_host", "credentials", "google")
async def test_already_configured(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Signing in to an account already set up stops the flow."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _sign_in(hass, result, hass_client_no_auth, aioclient_mock)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("current_request_with_host", "credentials")
@pytest.mark.parametrize(
    ("status", "reason", "abort"),
    [
        (HTTPStatus.FORBIDDEN, "accessNotConfigured", "gmail_api_disabled"),
        (HTTPStatus.INTERNAL_SERVER_ERROR, "backendError", "cannot_connect"),
    ],
)
async def test_profile_failure_aborts(
    hass: HomeAssistant,
    google: FakeGoogle,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    reason: str,
    abort: str,
) -> None:
    """Gmail failing right after sign-in stops the flow with the reason."""
    google.fail("GET profile", status, reason)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _sign_in(hass, result, hass_client_no_auth, aioclient_mock)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == abort


@pytest.mark.usefixtures("current_request_with_host", "credentials")
@pytest.mark.parametrize(
    ("key", "status", "reason", "errors"),
    [
        ("PUT topic", 403, "SERVICE_DISABLED", {"base": "pubsub_api_disabled"}),
        ("PUT topic", 404, "notFound", {CONF_PROJECT_ID: "project_not_found"}),
        ("PUT topic", 403, "forbidden", {CONF_PROJECT_ID: "permission_denied"}),
        ("PUT topic", 500, "backendError", {"base": "cannot_connect"}),
        ("POST watch", 403, "accessNotConfigured", {"base": "gmail_api_disabled"}),
        ("POST watch", 400, "invalidArgument", {CONF_PROJECT_ID: "watch_failed"}),
    ],
)
async def test_project_errors_recover(
    hass: HomeAssistant,
    google: FakeGoogle,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    key: str,
    status: int,
    reason: str,
    errors: dict[str, str],
) -> None:
    """Each project problem shows on the form, and fixing it creates the entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _sign_in(hass, result, hass_client_no_auth, aioclient_mock)
    google.fail(key, status, reason)

    result = await _project(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "project"
    assert result["errors"] == errors

    google.failures.clear()
    result = await _project(hass, result)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == EMAIL


@pytest.mark.usefixtures("current_request_with_host", "credentials")
@pytest.mark.parametrize("key", ["PUT topic", "POST watch"])
async def test_project_connection_error_recovers(
    hass: HomeAssistant,
    google: FakeGoogle,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    key: str,
) -> None:
    """Google being unreachable shows on the form, and a retry creates the entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _sign_in(hass, result, hass_client_no_auth, aioclient_mock)
    google.raises[key] = ClientConnectionError("unreachable")

    result = await _project(hass, result)
    assert result["errors"] == {"base": "cannot_connect"}

    google.raises.clear()
    result = await _project(hass, result)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == EMAIL


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_updates_token(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Signing in again stores the new token and access, then reloads."""
    result = await init_integration.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await _sign_in(
        hass, result, hass_client_no_auth, aioclient_mock, ACCESS_MODIFY
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert init_integration.unique_id == EMAIL
    assert init_integration.data["token"]["access_token"] == "new-access"
    assert init_integration.data[CONF_ACCESS] == ACCESS_MODIFY
    assert init_integration.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_wrong_account(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    google: FakeGoogle,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Signing in as another account does not overwrite this one."""
    google.email = "other@example.com"
    result = await init_integration.start_reauth_flow(hass)
    result = await _sign_in(hass, result, hass_client_no_auth, aioclient_mock)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert init_integration.data["token"]["access_token"] == "access-1"


@pytest.mark.usefixtures("current_request_with_host", "credentials")
async def test_reauth_after_migration_asks_for_project(
    hass: HomeAssistant,
    google: FakeGoogle,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """An entry migrated from 1.x names its project during the sign-in."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=EMAIL,
        version=2,
        data={
            "auth_implementation": DOMAIN,
            "token": {**make_token(), "scope": "https://mail.google.com/"},
            CONF_EMAIL: EMAIL,
            CONF_ACCESS: ACCESS_READ_ONLY,
            CONF_WEBHOOK_ID: "b" * 64,
        },
        options={CONF_LABEL: "SENT"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    result = await entry.start_reauth_flow(hass)
    result = await _sign_in(hass, result, hass_client_no_auth, aioclient_mock)
    assert result["step_id"] == "project"
    result = await _project(hass, result, "SENT")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PROJECT_ID] == PROJECT
    assert entry.data[CONF_WEBHOOK_ID] == "b" * 64
    assert entry.state is ConfigEntryState.LOADED
    assert google.watches[-1]["labelIds"] == ["SENT"]


@pytest.mark.usefixtures("current_request_with_host", "google")
async def test_reconfigure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Reconfiguring changes the access level and the project."""
    result = await init_integration.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await _sign_in(
        hass, result, hass_client_no_auth, aioclient_mock, ACCESS_MODIFY
    )
    assert result["step_id"] == "project"
    result = await _project(hass, result)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_integration.data[CONF_ACCESS] == ACCESS_MODIFY
    assert init_integration.state is ConfigEntryState.LOADED
    assert init_integration.runtime_data.can_modify


async def test_options_change_label(
    hass: HomeAssistant, init_integration: MockConfigEntry, google: FakeGoogle
) -> None:
    """Choosing another label reloads the entry, watching that label."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_LABEL: "Label_1"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert init_integration.options == {CONF_LABEL: "Label_1"}
    assert google.watches[-1]["labelIds"] == ["Label_1"]
    assert init_integration.runtime_data.label_name == "Receipts"


@pytest.mark.usefixtures("credentials", "google")
async def test_options_need_a_loaded_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """The labels come from the running account, so options wait for it to load."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
