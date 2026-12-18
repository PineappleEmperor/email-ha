"""Config, reauth, reconfigure and options flows for a Gmail account."""

from collections.abc import Mapping
import logging
from typing import Any, override

from aiohttp import ClientError
from homeassistant.components import webhook
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_WEBHOOK_ID
from homeassistant.core import callback
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import probatio

from .api import (
    ApiDisabledError,
    ApiError,
    ApiNotFoundError,
    GmailClient,
    PubSubClient,
    TokenGetter,
    resource_names,
)
from .const import (
    ACCESS_MODIFY,
    ACCESS_READ_ONLY,
    CONF_ACCESS,
    CONF_LABEL,
    CONF_PROJECT_ID,
    DEFAULT_LABEL,
    DOMAIN,
    SCOPES,
)

_LOGGER = logging.getLogger(__name__)


def _access_schema(default: str) -> probatio.Schema:
    """Ask for the access level."""
    return probatio.Schema(
        {
            probatio.Required(CONF_ACCESS, default=default): SelectSelector(
                SelectSelectorConfig(
                    options=[ACCESS_READ_ONLY, ACCESS_MODIFY],
                    translation_key=CONF_ACCESS,
                    mode=SelectSelectorMode.LIST,
                )
            )
        }
    )


def _label_selector(labels: Mapping[str, str]) -> SelectSelector:
    """Offer the account's labels, by name."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=label_id, label=name)
                for label_id, name in sorted(labels.items(), key=lambda item: item[1])
            ],
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


class OAuth2FlowHandler(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Choose access, sign in with Google, then name the project and the label."""

    DOMAIN = DOMAIN
    VERSION = 2
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Start with nothing chosen."""
        super().__init__()
        self._access = ACCESS_READ_ONLY
        self._email = ""
        self._token_data: dict[str, Any] = {}
        self._labels: dict[str, str] = {}

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return the flow's logger."""
        return _LOGGER

    @property
    @override
    def extra_authorize_data(self) -> dict[str, str]:
        """Ask for the chosen scopes, offline, so Google returns a refresh token."""
        return {
            "scope": " ".join(SCOPES[self._access]),
            "access_type": "offline",
            "prompt": "consent",
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the access level, then hand over to Google."""
        if not await config_entry_oauth2_flow.async_get_implementations(
            self.hass, DOMAIN
        ):
            return self.async_abort(reason="missing_credentials")
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=_access_schema(ACCESS_READ_ONLY)
            )
        self._access = user_input[CONF_ACCESS]
        return await self.async_step_pick_implementation()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Sign in again, for a refused token or an upgrade from 1.x."""
        self._access = entry_data.get(CONF_ACCESS, ACCESS_READ_ONLY)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the access level, then hand over to Google."""
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm", data_schema=_access_schema(self._access)
            )
        self._access = user_input[CONF_ACCESS]
        return await self.async_step_pick_implementation()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the access level or the project, signing in again."""
        entry = self._get_reconfigure_entry()
        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=_access_schema(
                    entry.data.get(CONF_ACCESS, ACCESS_READ_ONLY)
                ),
            )
        self._access = user_input[CONF_ACCESS]
        return await self.async_step_pick_implementation()

    @override
    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Identify the account from its profile, then ask for the project."""
        gmail = GmailClient(
            async_get_clientsession(self.hass), self._static_token(data)
        )
        try:
            profile = await gmail.get_profile()
            labels = await gmail.list_labels()
        except ApiDisabledError:
            return self.async_abort(reason="gmail_api_disabled")
        except ApiError, ClientError, TimeoutError:
            return self.async_abort(reason="cannot_connect")
        self._email = str(profile["emailAddress"]).casefold()
        self._token_data = data
        self._labels = {
            str(lab["id"]): str(lab.get("name", lab["id"])) for lab in labels
        }
        await self.async_set_unique_id(self._email)
        if self.source in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
            self._abort_if_unique_id_mismatch(reason="wrong_account")
        else:
            self._abort_if_unique_id_configured()
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if CONF_PROJECT_ID in entry.data:
                return self.async_update_reload_and_abort(
                    entry, data_updates={**data, CONF_ACCESS: self._access}
                )
        return await self.async_step_project()

    async def async_step_project(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the project and the label, then check Gmail can publish to it."""
        existing = self._existing_entry()
        current = {**existing.data, **existing.options} if existing else {}
        errors: dict[str, str] = {}
        if user_input is not None:
            project_id = user_input[CONF_PROJECT_ID].strip()
            label = user_input[CONF_LABEL]
            errors = await self._async_provision(project_id, label)
            if not errors:
                return self._finish(project_id, label)
            current = {**current, **user_input}
        return self.async_show_form(
            step_id="project",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_PROJECT_ID, default=current.get(CONF_PROJECT_ID, "")
                    ): str,
                    probatio.Required(
                        CONF_LABEL, default=current.get(CONF_LABEL, DEFAULT_LABEL)
                    ): _label_selector(self._labels),
                }
            ),
            errors=errors,
            description_placeholders={"email": self._email},
        )

    async def _async_provision(self, project_id: str, label: str) -> dict[str, str]:
        """Create the topic and subscription, then watch once; return any errors."""
        session = async_get_clientsession(self.hass)
        token = self._static_token(self._token_data)
        pubsub = PubSubClient(session, token, project_id)
        topic, subscription = resource_names(self._email)
        try:
            await pubsub.ensure_topic(topic)
            await pubsub.ensure_gmail_publisher(topic)
            await pubsub.ensure_subscription(subscription, topic, None)
        except ApiDisabledError:
            return {"base": "pubsub_api_disabled"}
        except ApiNotFoundError:
            return {CONF_PROJECT_ID: "project_not_found"}
        except ApiError as err:
            if err.status == 403:
                return {CONF_PROJECT_ID: "permission_denied"}
            return {"base": "cannot_connect"}
        except ClientError, TimeoutError:
            return {"base": "cannot_connect"}
        try:
            await GmailClient(session, token).watch(pubsub.topic_path(topic), [label])
        except ApiDisabledError:
            return {"base": "gmail_api_disabled"}
        except ApiError:
            return {CONF_PROJECT_ID: "watch_failed"}
        except ClientError, TimeoutError:
            return {"base": "cannot_connect"}
        return {}

    def _finish(self, project_id: str, label: str) -> ConfigFlowResult:
        """Create the entry, or update the one being signed in again."""
        existing = self._existing_entry()
        data = {
            **self._token_data,
            CONF_EMAIL: self._email,
            CONF_ACCESS: self._access,
            CONF_PROJECT_ID: project_id,
            CONF_WEBHOOK_ID: (existing.data.get(CONF_WEBHOOK_ID) if existing else None)
            or webhook.async_generate_id(),
        }
        if existing is None:
            return self.async_create_entry(
                title=self._email, data=data, options={CONF_LABEL: label}
            )
        return self.async_update_reload_and_abort(
            existing, data_updates=data, options={**existing.options, CONF_LABEL: label}
        )

    def _existing_entry(self) -> ConfigEntry | None:
        """Return the entry a reauth or reconfigure flow is for."""
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    @staticmethod
    def _static_token(data: Mapping[str, Any]) -> TokenGetter:
        """Return a token getter for the token the flow has just received."""
        access_token = str(data["token"]["access_token"])

        async def _token() -> str:
            return access_token

        return _token

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> EmailOptionsFlow:
        """Return the options flow."""
        return EmailOptionsFlow()


class EmailOptionsFlow(OptionsFlowWithReload):
    """Change the watched label; the entry reloads when it changes."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the label."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        coordinator = self.config_entry.runtime_data
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_LABEL, default=coordinator.label_id
                    ): _label_selector(coordinator.labels)
                }
            ),
        )
