"""Coordinator holding one mailbox's state, pushed by IMAP IDLE with a fallback poll."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import time
from typing import Any, override

import aioimaplib
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    OAuth2TokenRequestBaseError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_FOLDER,
    DEFAULT_FOLDER,
    DOMAIN,
    EVENT_NEW_EMAIL,
    FOLDER_REFRESH_INTERVAL,
    GMAIL_IMAP_HOST,
    GMAIL_IMAP_PORT,
    IDLE_FALLBACK_POLL_INTERVAL,
    IDLE_PUSH_WAIT_TIMEOUT,
    IDLE_RECONNECT_DELAYS,
    POLL_FETCH_COUNT,
    TOKEN_MIN_VALIDITY,
)
from .imap_client import ImapAuthError, ImapClient, ImapClientError

_LOGGER = logging.getLogger(__name__)

type EmailConfigEntry = ConfigEntry[EmailDataUpdateCoordinator]


@dataclass
class EmailData:
    """The state of one account's monitored folder."""

    emails: list[dict[str, Any]] = field(default_factory=list)
    unread_count: int = 0
    total_count: int = 0
    folders: list[str] = field(default_factory=list)

    @property
    def latest_email(self) -> dict[str, Any] | None:
        """Return the most recent email, or None when the folder is empty."""
        return self.emails[0] if self.emails else None


class EmailDataUpdateCoordinator(DataUpdateCoordinator[EmailData]):
    """Pushes mailbox state from IMAP IDLE, with a slow poll behind it."""

    config_entry: EmailConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EmailConfigEntry,
        oauth_session: OAuth2Session,
    ) -> None:
        """Read the account and folder off the entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}:{config_entry.data[CONF_EMAIL]}",
            update_interval=timedelta(seconds=IDLE_FALLBACK_POLL_INTERVAL),
        )
        self.oauth_session = oauth_session
        self.email: str = config_entry.data[CONF_EMAIL]
        settings = {**config_entry.data, **config_entry.options}
        self.folder: str = settings.get(CONF_FOLDER, DEFAULT_FOLDER)
        self._last_uid: str | None = None
        self._cached_folders: list[str] = []
        self._folders_fetched_at: float | None = None

    async def async_access_token(self) -> str:
        """Return an access token with at least TOKEN_MIN_VALIDITY seconds left."""
        token: dict[str, Any] = self.oauth_session.token
        if token.get("expires_at", 0) - time.time() < TOKEN_MIN_VALIDITY:
            # Mark the stored token expired so the session refreshes it now, through its
            # own lock, reauth handling and entry update.
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={
                    **self.config_entry.data,
                    "token": {**token, "expires_at": time.time() - 1},
                },
            )
        await self.oauth_session.async_ensure_token_valid()
        return str(self.oauth_session.token["access_token"])

    async def _async_fetch_data(self, client: ImapClient) -> EmailData:
        """Read the folder's counts and newest messages over an open connection."""
        status = await client.get_folder_status(self.folder)
        now = time.monotonic()
        if (
            self._folders_fetched_at is None
            or now - self._folders_fetched_at > FOLDER_REFRESH_INTERVAL
        ):
            self._cached_folders = await client.list_folders()
            self._folders_fetched_at = now
        emails = await client.search_emails(self.folder, "ALL", POLL_FETCH_COUNT)
        return EmailData(
            emails=emails,
            unread_count=status["unseen"],
            total_count=status["messages"],
            folders=self._cached_folders,
        )

    @override
    async def _async_update_data(self) -> EmailData:
        """Poll over a short-lived connection."""
        access_token = await self.async_access_token()
        try:
            async with ImapClient(GMAIL_IMAP_HOST, GMAIL_IMAP_PORT) as client:
                await client.connect(self.email, access_token)
                data = await self._async_fetch_data(client)
        except ImapAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="imap_auth_failed"
            ) from err
        except (OSError, aioimaplib.AioImapException, ImapClientError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="imap_error",
                translation_placeholders={"error": f"{type(err).__name__}: {err}"},
            ) from err
        self._fire_new_email_event(data)
        return data

    async def async_query(
        self,
        folder: str,
        criteria: str,
        max_results: int,
        *,
        include_full_body: bool,
        include_attachments: bool,
    ) -> list[dict[str, Any]]:
        """Run an IMAP search over a connection of its own."""
        access_token = await self.async_access_token()
        async with ImapClient(GMAIL_IMAP_HOST, GMAIL_IMAP_PORT) as client:
            await client.connect(self.email, access_token)
            return await client.search_emails(
                folder,
                criteria,
                max_results,
                include_full_body=include_full_body,
                include_attachments=include_attachments,
            )

    def start_idle(self) -> None:
        """Start the IDLE loop on a task the config entry cancels when it unloads."""
        self.config_entry.async_create_background_task(
            self.hass, self._async_idle_loop(), name=f"{DOMAIN}:idle:{self.email}"
        )

    async def _async_idle_loop(self) -> None:
        """Hold an IDLE session open, reconnecting with backoff when it drops."""
        attempt = 0
        while True:
            try:
                await self._async_run_idle_session()
            except ImapAuthError, OAuth2TokenRequestReauthError:
                # A refused refresh token has already started reauth in the session;
                # starting it again for the same entry is a no-op.
                self.config_entry.async_start_reauth(self.hass)
                return
            except (
                OSError,
                aioimaplib.AioImapException,
                ImapClientError,
                OAuth2TokenRequestBaseError,
            ) as err:
                delay = IDLE_RECONNECT_DELAYS[
                    min(attempt, len(IDLE_RECONNECT_DELAYS) - 1)
                ]
                _LOGGER.debug(
                    "IDLE dropped for %s, retrying in %ss: %s", self.email, delay, err
                )
                await asyncio.sleep(delay)
                attempt += 1
            else:
                attempt = 0

    async def _async_run_idle_session(self) -> None:
        """Run one IDLE session until its token is about to expire."""
        access_token = await self.async_access_token()
        expires_at: float = self.oauth_session.token.get("expires_at", 0)
        async with ImapClient(GMAIL_IMAP_HOST, GMAIL_IMAP_PORT) as client:
            await client.connect(self.email, access_token)
            while time.time() < expires_at - TOKEN_MIN_VALIDITY:
                data = await self._async_fetch_data(client)
                self.async_set_updated_data(data)
                self._fire_new_email_event(data)
                timeout = min(
                    float(IDLE_PUSH_WAIT_TIMEOUT),
                    max(60.0, expires_at - time.time() - 60),
                )
                push = await client.idle_wait(timeout)
                _LOGGER.debug("IDLE woke for %s: %s", self.email, push)

    def _fire_new_email_event(self, data: EmailData) -> None:
        """Fire EVENT_NEW_EMAIL when the newest message has changed."""
        latest = data.latest_email
        if latest is None:
            return
        new_uid = latest["uid"]
        if new_uid == self._last_uid:
            return
        if self._last_uid is not None:
            self.hass.bus.async_fire(
                EVENT_NEW_EMAIL,
                {"email_address": self.email, "folder": self.folder, **latest},
            )
        self._last_uid = new_uid
