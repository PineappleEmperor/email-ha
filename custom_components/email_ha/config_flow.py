"""Config, reauth and options flows for a Gmail account signed in with OAuth2."""

from collections.abc import Mapping
import logging
from typing import Any, override

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL
from homeassistant.core import callback
from homeassistant.helpers import config_entry_oauth2_flow
import probatio

from .const import CONF_FOLDER, DEFAULT_FOLDER, DOMAIN, GMAIL_SCOPES

_LOGGER = logging.getLogger(__name__)


def _folder_schema(default: str) -> probatio.Schema:
    """Ask which folder to watch."""
    return probatio.Schema({probatio.Required(CONF_FOLDER, default=default): str})


class OAuth2FlowHandler(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Ask for the address, sign in with Google, then ask for the folder."""

    DOMAIN = DOMAIN

    def __init__(self) -> None:
        """Start with no account chosen."""
        super().__init__()
        self._email = ""
        self._token_data: dict[str, Any] = {}

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return the flow's logger."""
        return _LOGGER

    @property
    @override
    def extra_authorize_data(self) -> dict[str, str]:
        """Ask for offline access, so Google returns a refresh token."""
        return {
            "scope": GMAIL_SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "login_hint": self._email,
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the Gmail address, then hand over to Google."""
        if user_input is None:
            implementations = await config_entry_oauth2_flow.async_get_implementations(
                self.hass, DOMAIN
            )
            if not implementations:
                return self.async_abort(reason="missing_credentials")
            return self.async_show_form(
                step_id="user",
                data_schema=probatio.Schema({probatio.Required(CONF_EMAIL): str}),
            )
        self._email = user_input[CONF_EMAIL].strip().lower()
        await self.async_set_unique_id(self._email)
        self._abort_if_unique_id_configured()
        return await self.async_step_pick_implementation()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Sign in again for an account whose token was refused."""
        self._email = entry_data[CONF_EMAIL]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm, then hand over to Google."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_pick_implementation()

    @override
    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Store a reauth's token, or ask a new account for its folder."""
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=data
            )
        self._token_data = data
        return await self.async_step_settings()

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask which folder to watch, then create the entry."""
        if user_input is None:
            return self.async_show_form(
                step_id="settings", data_schema=_folder_schema(DEFAULT_FOLDER)
            )
        return self.async_create_entry(
            title=self._email,
            data={
                **self._token_data,
                CONF_EMAIL: self._email,
                CONF_FOLDER: user_input[CONF_FOLDER],
            },
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> EmailOptionsFlow:
        """Return the options flow."""
        return EmailOptionsFlow()


class EmailOptionsFlow(OptionsFlowWithReload):
    """Change the watched folder; the entry reloads when it changes."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the folder."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init",
            data_schema=_folder_schema(current.get(CONF_FOLDER, DEFAULT_FOLDER)),
        )
