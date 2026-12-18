"""Coordinator for one Gmail account: label state, history catch-up and the watch."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
import time
from typing import Any, override

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, OAuth2TokenRequestBaseError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    ApiAuthError,
    ApiDisabledError,
    ApiError,
    ApiNotFoundError,
    GmailClient,
    PubSubClient,
    resource_names,
)
from .const import (
    ACCESS_MODIFY,
    CONF_ACCESS,
    CONF_HISTORY_ID,
    CONF_LABEL,
    DEFAULT_LABEL,
    DOMAIN,
    EVENT_NEW_EMAIL,
    FALLBACK_INTERVAL,
    LABEL_REFRESH_INTERVAL,
    NOTIFY_COOLDOWN,
    RECENT_COUNT,
)
from .parsing import parse_metadata

_LOGGER = logging.getLogger(__name__)

type EmailConfigEntry = ConfigEntry[GmailCoordinator]
type NewEmailListener = Callable[[dict[str, Any]], None]

# What the new-email event and the event entity say about each email.
EVENT_EMAIL_FIELDS = (
    "message_id",
    "thread_id",
    "subject",
    "sender_name",
    "sender_email",
    "date",
)


@dataclass
class EmailData:
    """The state of the watched label."""

    emails: list[dict[str, Any]] = field(default_factory=list)
    unread_count: int = 0
    total_count: int = 0
    labels: dict[str, str] = field(default_factory=dict)

    @property
    def latest_email(self) -> dict[str, Any] | None:
        """Return the newest message, or None when the label is empty."""
        return self.emails[0] if self.emails else None


@contextmanager
def api_errors() -> Iterator[None]:
    """Turn API failures into the exceptions a coordinator update raises."""
    try:
        yield
    except OAuth2TokenRequestBaseError:
        # Home Assistant's own token errors already say whether to retry or reauth.
        raise
    except ApiAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except ApiDisabledError as err:
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="api_disabled",
            translation_placeholders={"error": str(err)},
        ) from err
    except (ApiError, ClientError, TimeoutError) as err:
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="api_error",
            translation_placeholders={"error": str(err)},
        ) from err


class GmailCoordinator(DataUpdateCoordinator[EmailData]):
    """Refreshes on each Gmail notification, with a slow poll behind it."""

    config_entry: EmailConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EmailConfigEntry,
        gmail: GmailClient,
        pubsub: PubSubClient,
    ) -> None:
        """Read the account and label off the entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}:{config_entry.data[CONF_EMAIL]}",
            update_interval=timedelta(seconds=FALLBACK_INTERVAL),
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=NOTIFY_COOLDOWN, immediate=False
            ),
        )
        self.gmail = gmail
        self.pubsub = pubsub
        self.email: str = config_entry.data[CONF_EMAIL]
        self.can_modify = config_entry.data.get(CONF_ACCESS) == ACCESS_MODIFY
        settings = {**config_entry.data, **config_entry.options}
        self.label_id: str = settings.get(CONF_LABEL, DEFAULT_LABEL)
        self.history_id: str | None = config_entry.data.get(CONF_HISTORY_ID)
        self.watch_expiration: datetime | None = None
        self.labels: dict[str, str] = {}
        self._labels_fetched_at: float | None = None
        self.topic, self.subscription = resource_names(self.email)
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.entry_id)},
            name=f"Gmail – {self.email.split('@')[0]}",
            manufacturer="Google",
            model="Gmail API",
            entry_type=DeviceEntryType.SERVICE,
        )
        self.device_id: str | None = None
        self._new_email_listeners: list[NewEmailListener] = []
        # Emails found before Home Assistant has started, held so that the event entity
        # and the integrations set up after this one hear of them too.
        self._held_emails: list[dict[str, Any]] | None = []

    @callback
    def async_add_new_email_listener(self, listener: NewEmailListener) -> CALLBACK_TYPE:
        """Call listener with each new email; return the function that stops it."""
        self._new_email_listeners.append(listener)
        return lambda: self._new_email_listeners.remove(listener)

    @callback
    def async_release_held_emails(self, _hass: HomeAssistant) -> None:
        """Announce the emails found before Home Assistant had started."""
        held, self._held_emails = self._held_emails or [], None
        for email in held:
            self._announce(email)

    @callback
    def _announce(self, email: dict[str, Any]) -> None:
        """Fire the event and tell the listeners, or hold the email until started."""
        if self._held_emails is not None:
            self._held_emails.append(email)
            return
        self.hass.bus.async_fire(
            EVENT_NEW_EMAIL,
            {
                "config_entry_id": self.config_entry.entry_id,
                "device_id": self.device_id,
                "email_address": self.email,
                **email,
            },
        )
        for listener in self._new_email_listeners:
            listener(email)

    @property
    def label_name(self) -> str:
        """Return the watched label's display name."""
        return self.labels.get(self.label_id, self.label_id)

    def label_id_for(self, name_or_id: str) -> str | None:
        """Return the ID of a label given by ID or by name, ignoring case."""
        if name_or_id in self.labels:
            return name_or_id
        wanted = name_or_id.casefold()
        return next((i for i, n in self.labels.items() if n.casefold() == wanted), None)

    async def _async_refresh_labels(self, *, force: bool = False) -> None:
        """Read the label list, at most once a day unless forced."""
        now = time.monotonic()
        if (
            not force
            and self._labels_fetched_at is not None
            and now - self._labels_fetched_at < LABEL_REFRESH_INTERVAL
        ):
            return
        self.labels = {
            str(label["id"]): str(label.get("name", label["id"]))
            for label in await self.gmail.list_labels()
        }
        self._labels_fetched_at = now

    @override
    async def _async_setup(self) -> None:
        """Register the device, resolve the label, and find the history start point."""
        # Before the first refresh, whose catch-up events carry the device's ID.
        self.device_id = (
            dr.async_get(self.hass)
            .async_get_or_create_from_info(
                config_entry_id=self.config_entry.entry_id,
                device_info=self.device_info,
            )
            .id
        )
        with api_errors():
            await self._async_refresh_labels(force=True)
            label_id = self.label_id_for(self.label_id)
            if label_id is None:
                # A deleted label must not stop the entry loading, or its options,
                # where another label is chosen, could not open.
                _LOGGER.warning(
                    "Label %s not found for %s; watching %s instead",
                    self.label_id,
                    self.email,
                    DEFAULT_LABEL,
                )
                label_id = DEFAULT_LABEL
            self.label_id = label_id
            if self.history_id is None:
                self.history_id = str((await self.gmail.get_profile())["historyId"])

    @override
    async def _async_update_data(self) -> EmailData:
        """Fire events for new mail, then read the label's counts and newest messages."""
        with api_errors():
            await self._async_process_history()
            await self._async_refresh_labels()
            label = await self.gmail.get_label(self.label_id)
            ids, _ = await self.gmail.list_messages(
                label_ids=[self.label_id], max_results=RECENT_COUNT
            )
            emails = [
                parse_metadata(await self.gmail.get_message(m["id"])) for m in ids
            ]
        return EmailData(
            emails=emails,
            unread_count=int(label.get("messagesUnread", 0)),
            total_count=int(label.get("messagesTotal", 0)),
            labels=dict(self.labels),
        )

    async def _async_process_history(self) -> None:
        """Fire EVENT_NEW_EMAIL once for each message added to the label since last time."""
        if self.history_id is None:
            self.history_id = str((await self.gmail.get_profile())["historyId"])
            return
        try:
            records, latest = await self.gmail.list_history(
                self.history_id, self.label_id
            )
        except ApiNotFoundError:
            # The start point is older than Gmail keeps; skip the gap rather than flood.
            self.history_id = str((await self.gmail.get_profile())["historyId"])
            return
        seen: set[str] = set()
        for record in records:
            for added in record.get("messagesAdded", []):
                message = added.get("message", {})
                message_id = message.get("id")
                if not message_id or message_id in seen:
                    continue
                if self.label_id not in message.get("labelIds", [self.label_id]):
                    continue
                seen.add(message_id)
                try:
                    details = parse_metadata(await self.gmail.get_message(message_id))
                except ApiNotFoundError:
                    continue
                # Events are recorded, so they carry no snippet, body or label list.
                self._announce(
                    {
                        "label": self.label_name,
                        **{key: details[key] for key in EVENT_EMAIL_FIELDS},
                    }
                )
        self.history_id = latest

    async def async_notify(self) -> None:
        """Refresh soon, after a notification that the mailbox changed."""
        await self.async_request_refresh()

    async def async_watch(self) -> None:
        """Ask Gmail to publish this label's changes, for the next 7 days."""
        response = await self.gmail.watch(
            self.pubsub.topic_path(self.topic), [self.label_id]
        )
        self.watch_expiration = datetime.fromtimestamp(
            int(response["expiration"]) / 1000, UTC
        )
        self.async_save_history()

    async def async_renew_watch(self, _now: datetime | None = None) -> None:
        """Renew the watch on its daily schedule, leaving failures to the next day."""
        try:
            await self.async_watch()
        except ApiAuthError:
            self.config_entry.async_start_reauth(self.hass)
        except (
            ApiError,
            ClientError,
            TimeoutError,
            OAuth2TokenRequestBaseError,
        ) as err:
            _LOGGER.warning(
                "Could not renew the Gmail watch for %s: %s", self.email, err
            )

    @callback
    def async_save_history(self) -> None:
        """Store the history point, so mail that arrives while stopped still fires events."""
        if self.history_id is None:
            return
        if self.config_entry.data.get(CONF_HISTORY_ID) == self.history_id:
            return
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={**self.config_entry.data, CONF_HISTORY_ID: self.history_id},
        )
