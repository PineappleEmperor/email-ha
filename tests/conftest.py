"""Fixtures for the integration's tests."""

import asyncio
from collections.abc import Generator
from dataclasses import dataclass, field
from email.message import EmailMessage
import time
from typing import Any
from unittest.mock import patch

from aioimaplib import Response
from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant.common import MockConfigEntry

# Without this import, setup fails with "Integration not found".
import custom_components  # noqa: F401
from custom_components.email_ha.const import CONF_FOLDER, DOMAIN

CLIENT_ID = "client-id"
CLIENT_SECRET = "client-secret"
EMAIL = "user@example.com"
TOKEN_URL = "https://oauth2.googleapis.com/token"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load integrations from custom_components/ in every test."""


def make_message(subject: str, sender: str = "Alice <alice@example.com>") -> bytes:
    """Build a raw RFC 822 message."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = EMAIL
    msg["Date"] = "Sun, 15 Nov 2026 10:00:00 +0000"
    msg.set_content(f"Body of {subject}, long enough to pass the literal filter.")
    return msg.as_bytes()


@dataclass
class FakeMailbox:
    """Server-side state the fake IMAP client reads."""

    messages: dict[str, bytes] = field(default_factory=dict)
    unseen: int = 0
    folders: list[str] = field(default_factory=lambda: ["INBOX", "[Gmail]/Sent Mail"])
    accept_tokens: set[str] | None = None
    logins: list[tuple[str, str]] = field(default_factory=list)
    push: asyncio.Event = field(default_factory=asyncio.Event)
    fail_connect: Exception | None = None
    fail_push: Exception | None = None


class FakeImap:
    """Stands in for aioimaplib.IMAP4_SSL, the external boundary."""

    mailbox: FakeMailbox

    def __init__(self, host: str, port: int) -> None:
        """Record where the integration connects."""
        self.host = host
        self.port = port

    async def wait_hello_from_server(self) -> None:
        """Greet, or fail as the mailbox says."""
        if self.mailbox.fail_connect is not None:
            raise self.mailbox.fail_connect

    async def xoauth2(self, user: str, token: bytes) -> Response:
        """Accept or refuse the token."""
        self.mailbox.logins.append((user, str(token)))
        accepted = self.mailbox.accept_tokens
        if accepted is not None and str(token) not in accepted:
            return Response("NO", [b"Invalid credentials (Failure)"])
        return Response("OK", [b"user authenticated"])

    async def logout(self) -> Response:
        """Close the session."""
        return Response("OK", [])

    async def list(self, reference: str, pattern: Any) -> Response:
        """List the folders."""
        lines = [
            f'(\\HasNoChildren) "/" "{name}"'.encode() for name in self.mailbox.folders
        ]
        lines.insert(0, b'(\\HasChildren \\Noselect) "/" "[Gmail]"')
        return Response("OK", [*lines, b"LIST completed"])

    async def status(self, folder: str, items: str) -> Response:
        """Report the counts."""
        total = len(self.mailbox.messages)
        unseen = self.mailbox.unseen
        return Response(
            "OK", [f'"{folder}" (MESSAGES {total} UNSEEN {unseen})'.encode()]
        )

    async def select(self, folder: str) -> Response:
        """Open a folder."""
        if folder not in self.mailbox.folders:
            return Response("NO", [b"Unknown Mailbox"])
        return Response("OK", [])

    async def uid_search(self, *criteria: str, charset: str | None = None) -> Response:
        """Return every UID."""
        return Response("OK", [" ".join(self.mailbox.messages).encode()])

    async def uid(self, command: str, uid: str, parts: str) -> Response:
        """Fetch one message."""
        raw = self.mailbox.messages[uid]
        return Response(
            "OK", [f"1 FETCH (UID {uid} BODY[] {{{len(raw)}}}".encode(), raw, b")"]
        )

    async def idle_start(self, timeout: float) -> asyncio.Future[None]:
        """Start IDLE."""
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        future.set_result(None)
        return future

    async def wait_server_push(self) -> list[bytes]:
        """Block until a test pushes."""
        await self.mailbox.push.wait()
        self.mailbox.push.clear()
        if (error := self.mailbox.fail_push) is not None:
            self.mailbox.fail_push = None
            raise error
        return [b"* 4 EXISTS"]

    def idle_done(self) -> None:
        """Leave IDLE."""


@pytest.fixture
def mailbox() -> Generator[FakeMailbox]:
    """Patch the IMAP transport with a fake mailbox holding three messages."""
    box = FakeMailbox(
        messages={
            "1": make_message("First"),
            "2": make_message("Second"),
            "3": make_message("Third"),
        },
        unseen=2,
    )
    FakeImap.mailbox = box
    with patch("aioimaplib.IMAP4_SSL", FakeImap):
        yield box


def make_token(
    expires_in: float = 3600, access_token: str = "access-1"
) -> dict[str, Any]:
    """Build a stored OAuth2 token."""
    return {
        "access_token": access_token,
        "refresh_token": "refresh-1",
        "expires_at": time.time() + expires_in,
        "expires_in": expires_in,
        "token_type": "Bearer",
        "scope": "https://mail.google.com/",
    }


@pytest.fixture
def token_expires_in() -> float:
    """Seconds the stored token stays valid for."""
    return 3600


@pytest.fixture
def config_entry(token_expires_in: float) -> MockConfigEntry:
    """A configured account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=EMAIL,
        unique_id=EMAIL,
        data={
            "auth_implementation": DOMAIN,
            "token": make_token(token_expires_in),
            CONF_EMAIL: EMAIL,
            CONF_FOLDER: "INBOX",
        },
    )


@pytest.fixture
async def credentials(hass: HomeAssistant) -> None:
    """Register the application credentials."""
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(
        hass, DOMAIN, ClientCredential(CLIENT_ID, CLIENT_SECRET), DOMAIN
    )


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    credentials: None,
    mailbox: FakeMailbox,
    config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set the integration up against the fake mailbox."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry
