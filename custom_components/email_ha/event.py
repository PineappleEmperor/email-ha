"""The new-email event entity of one Gmail account."""

from typing import Any, override

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import EmailConfigEntry, GmailCoordinator

PARALLEL_UPDATES = 0

EVENT_TYPE_NEW_EMAIL = "new_email"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EmailConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the account's new-email event entity."""
    async_add_entities([NewEmailEvent(entry.runtime_data)])


class NewEmailEvent(CoordinatorEntity[GmailCoordinator], EventEntity):
    """Fires once for each message added to the watched label."""

    _attr_has_entity_name = True
    _attr_translation_key = "new_email"
    _attr_event_types = [EVENT_TYPE_NEW_EMAIL]

    def __init__(self, coordinator: GmailCoordinator) -> None:
        """Tie the entity to the account's device."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_new_email"
        self._attr_device_info = coordinator.device_info

    @override
    async def async_added_to_hass(self) -> None:
        """Listen for new emails until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_new_email_listener(self._async_new_email)
        )

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Keep the listener, which is keyed on the account, not the entity ID."""
        super().async_entity_id_changed(old_entity_id)

    @callback
    def _async_new_email(self, email: dict[str, Any]) -> None:
        """Fire the event for one new email."""
        self._trigger_event(EVENT_TYPE_NEW_EMAIL, email)
        self.async_write_ha_state()
