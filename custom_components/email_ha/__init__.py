"""The Email HA integration: a Gmail mailbox over IMAP, signed in with OAuth2."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import EmailConfigEntry, EmailDataUpdateCoordinator
from .services import async_setup_services

PLATFORMS = [Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EmailConfigEntry) -> None:
    """Connect to the mailbox, then start the IDLE loop."""
    implementation = await async_get_config_entry_implementation(hass, entry)
    coordinator = EmailDataUpdateCoordinator(
        hass, entry, OAuth2Session(hass, entry, implementation)
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_idle()


async def async_unload_entry(hass: HomeAssistant, entry: EmailConfigEntry) -> None:
    """Unload the sensors; the entry cancels the IDLE task itself."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
