"""The Email HA integration: a Gmail account through the Gmail API and Cloud Pub/Sub."""

from datetime import timedelta
import logging

from aiohttp import ClientError
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_WEBHOOK_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType

from .api import (
    ApiAuthError,
    ApiError,
    GmailClient,
    PubSubClient,
    TokenGetter,
    resource_names,
)
from .const import (
    ACCESS_MODIFY,
    ACCESS_READ_ONLY,
    CONF_ACCESS,
    CONF_DELIVERY,
    CONF_LABEL,
    CONF_PROJECT_ID,
    DEFAULT_LABEL,
    DELIVERY_CLOUDHOOK,
    DOMAIN,
    IMAP_FOLDER_LABELS,
    SCOPE_PUBSUB,
    SCOPES,
    WATCH_RENEW_INTERVAL,
)
from .coordinator import EmailConfigEntry, GmailCoordinator
from .push import async_setup_delivery
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.EVENT, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# The scope 1.x asked for, which covers every Gmail API call.
SCOPE_FULL_MAIL = "https://mail.google.com/"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions."""
    async_setup_services(hass)
    return True


def token_getter(session: OAuth2Session) -> TokenGetter:
    """Return a coroutine giving the session's access token, refreshed when due."""

    async def _token() -> str:
        await session.async_ensure_token_valid()
        return str(session.token["access_token"])

    return _token


def _has_scopes(entry: ConfigEntry) -> bool:
    """Return whether the stored token was granted every scope this version needs."""
    granted = entry.data["token"].get("scope")
    if granted is None:
        return True
    scopes = set(str(granted).split())
    gmail_scope = SCOPES[entry.data.get(CONF_ACCESS, ACCESS_READ_ONLY)][0]
    gmail_ok = bool(scopes & {gmail_scope, SCOPES[ACCESS_MODIFY][0], SCOPE_FULL_MAIL})
    return gmail_ok and SCOPE_PUBSUB in scopes


async def async_setup_entry(hass: HomeAssistant, entry: EmailConfigEntry) -> None:
    """Read the mailbox, start notifications, then add the sensors."""
    if CONF_PROJECT_ID not in entry.data or not _has_scopes(entry):
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="upgrade_required"
        )
    implementation = await async_get_config_entry_implementation(hass, entry)
    token = token_getter(OAuth2Session(hass, entry, implementation))
    websession = async_get_clientsession(hass)
    coordinator = GmailCoordinator(
        hass,
        entry,
        GmailClient(websession, token),
        PubSubClient(websession, token, entry.data[CONF_PROJECT_ID]),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    try:
        await async_setup_delivery(hass, entry)
        await coordinator.async_watch()
    except ApiAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except (ApiError, ClientError, TimeoutError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="notifications_failed",
            translation_placeholders={"error": str(err)},
        ) from err
    entry.async_on_unload(
        async_track_time_interval(
            hass, coordinator.async_renew_watch, timedelta(seconds=WATCH_RENEW_INTERVAL)
        )
    )
    entry.async_on_unload(coordinator.async_save_history)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The first refresh's catch-up ran before the event entity, and before the
    # integrations that depend on this one, could listen; announce it once started.
    entry.async_on_unload(async_at_started(hass, coordinator.async_release_held_emails))


async def async_unload_entry(hass: HomeAssistant, entry: EmailConfigEntry) -> None:
    """Unload the sensors; the entry stops its own webhook, pull task and timer."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Bring a 1.x IMAP entry to the Gmail API's version 2."""
    if entry.version > 1:
        return
    folder = {**entry.data, **entry.options}.get("folder", DEFAULT_LABEL)
    data = {
        key: value
        for key, value in entry.data.items()
        if key not in ("folder", "scan_interval")
    }
    data[CONF_ACCESS] = ACCESS_READ_ONLY
    data[CONF_WEBHOOK_ID] = webhook.async_generate_id()
    hass.config_entries.async_update_entry(
        entry,
        data=data,
        options={CONF_LABEL: IMAP_FOLDER_LABELS.get(folder, folder)},
        version=2,
        minor_version=1,
    )


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Stop the watch and delete the Pub/Sub resources, as far as Google allows."""
    webhook_id = entry.data.get(CONF_WEBHOOK_ID)
    if (
        webhook_id
        and entry.data.get(CONF_DELIVERY) == DELIVERY_CLOUDHOOK
        and "cloud" in hass.config.components
    ):
        # Cloud is loaded, so importing it here costs nothing; see push.py.
        from homeassistant.components import cloud  # noqa: PLC0415

        try:
            await cloud.async_delete_cloudhook(hass, webhook_id)
        except HomeAssistantError as err:
            _LOGGER.warning("Could not delete the cloudhook: %s", err)
    if CONF_PROJECT_ID not in entry.data:
        return
    try:
        implementation = await async_get_config_entry_implementation(hass, entry)
        token = token_getter(OAuth2Session(hass, entry, implementation))
        websession = async_get_clientsession(hass)
        topic, subscription = resource_names(entry.data["email"])
        await GmailClient(websession, token).stop()
        await PubSubClient(websession, token, entry.data[CONF_PROJECT_ID]).delete(
            subscription, topic
        )
    except (ApiError, ClientError, TimeoutError, HomeAssistantError) as err:
        _LOGGER.warning(
            "Could not remove the Gmail watch or Pub/Sub resources; delete "
            "them in the Google Cloud console: %s",
            err,
        )
