"""Sensors for one Gmail account's watched label."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_LABEL, ATTR_MESSAGE_ID, DOMAIN
from .coordinator import EmailConfigEntry, EmailData, GmailCoordinator

PARALLEL_UPDATES = 0

ATTR_SENDER_EMAIL = "sender_email"
ATTR_SENDER_NAME = "sender_name"
ATTR_SUBJECT = "subject"

# Home Assistant refuses a state longer than this.
MAX_STATE_LENGTH = 255


def _last_subject(data: EmailData) -> str | None:
    """Return the newest message's subject, cut to the longest state allowed."""
    if (latest := data.latest_email) is None:
        return None
    return (latest.get(ATTR_SUBJECT) or "(no subject)")[:MAX_STATE_LENGTH]


def _last_attributes(data: EmailData, label: str) -> dict[str, Any]:
    """Describe the newest message and the two before it."""
    if (latest := data.latest_email) is None:
        return {}
    return {
        ATTR_SENDER_NAME: latest.get(ATTR_SENDER_NAME),
        ATTR_SENDER_EMAIL: latest.get(ATTR_SENDER_EMAIL),
        "date": latest.get("date"),
        ATTR_MESSAGE_ID: latest.get(ATTR_MESSAGE_ID),
        "thread_id": latest.get("thread_id"),
        ATTR_LABEL: label,
        "recent_emails": [
            {
                ATTR_SUBJECT: email.get(ATTR_SUBJECT),
                ATTR_SENDER_NAME: email.get(ATTR_SENDER_NAME),
                ATTR_SENDER_EMAIL: email.get(ATTR_SENDER_EMAIL),
            }
            for email in data.emails[:3]
        ],
    }


@dataclass(frozen=True, kw_only=True)
class EmailSensorDescription(SensorEntityDescription):
    """Describes one sensor and where its value comes from."""

    value_fn: Callable[[EmailData], StateType]
    attributes_fn: Callable[[EmailData, str], dict[str, Any]]


SENSORS: tuple[EmailSensorDescription, ...] = (
    EmailSensorDescription(
        key="unread_count",
        translation_key="unread_count",
        native_unit_of_measurement="messages",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.unread_count,
        attributes_fn=lambda data, label: {ATTR_LABEL: label},
    ),
    EmailSensorDescription(
        key="total_count",
        translation_key="total_count",
        native_unit_of_measurement="messages",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.total_count,
        attributes_fn=lambda data, label: {ATTR_LABEL: label},
    ),
    EmailSensorDescription(
        key="folders",
        translation_key="folders",
        native_unit_of_measurement="labels",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: len(data.labels),
        attributes_fn=lambda data, label: {"labels": sorted(data.labels.values())},
    ),
    EmailSensorDescription(
        key="last_email",
        translation_key="last_email",
        value_fn=_last_subject,
        attributes_fn=_last_attributes,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EmailConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one sensor per description."""
    coordinator = entry.runtime_data
    async_add_entities(EmailSensor(coordinator, description) for description in SENSORS)


class EmailSensor(CoordinatorEntity[GmailCoordinator], SensorEntity):
    """One value read off the account's coordinator."""

    _attr_has_entity_name = True
    entity_description: EmailSensorDescription

    def __init__(
        self,
        coordinator: GmailCoordinator,
        description: EmailSensorDescription,
    ) -> None:
        """Tie the sensor to the account's device."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"Gmail – {entry.data[CONF_EMAIL].split('@')[0]}",
            manufacturer="Google",
            model="Gmail API",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return the value from the coordinator's data."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the attributes from the coordinator's data."""
        return self.entity_description.attributes_fn(
            self.coordinator.data, self.coordinator.label_name
        )
