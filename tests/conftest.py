"""Fixtures for the integration's tests: a fake Google behind the HTTP boundary."""

import base64
from dataclasses import dataclass, field
from email.message import EmailMessage
from http import HTTPStatus
import re
import time
from typing import Any

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.const import CONF_EMAIL, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

# Without this import, setup fails with "Integration not found".
import custom_components  # noqa: F401
from custom_components.email_ha.const import (
    ACCESS_READ_ONLY,
    CONF_ACCESS,
    CONF_LABEL,
    CONF_PROJECT_ID,
    DOMAIN,
    SCOPES,
)

CLIENT_ID = "client-id"
CLIENT_SECRET = "client-secret"
EMAIL = "user@example.com"
PROJECT = "my-project"
TOKEN_URL = "https://oauth2.googleapis.com/token"
WEBHOOK_ID = "a" * 64
GMAIL_PREFIX = "/gmail/v1/users/me/"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load integrations from custom_components/ in every test."""


def make_raw(subject: str, sender: str, body: str) -> bytes:
    """Build a raw RFC 822 message."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = EMAIL
    msg["Date"] = "Sun, 15 Nov 2026 10:00:00 +0000"
    msg.set_content(body)
    return msg.as_bytes()


def _key(method: str, url: URL) -> str:
    """Name a request the way FakeGoogle.fail takes it, such as 'GET labels/*'."""
    if url.host == "gmail.googleapis.com":
        path = url.path.removeprefix(GMAIL_PREFIX)
        path = re.sub(r"^(labels|messages)/[^/]+", r"\1/*", path)
        return f"{method} {path}"
    name, _, verb = url.path.removeprefix("/v1/").partition(":")
    kind = "subscription" if "/subscriptions/" in name else "topic"
    return f"{method} {kind}{':' + verb if verb else ''}"


@dataclass
class FakeGoogle:
    """The Gmail and Pub/Sub state the integration reads and changes."""

    email: str = EMAIL
    history_id: int = 100
    oldest_history: int = 0
    labels: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "INBOX": {"id": "INBOX", "name": "INBOX"},
            "SENT": {"id": "SENT", "name": "SENT"},
            "UNREAD": {"id": "UNREAD", "name": "UNREAD"},
            "TRASH": {"id": "TRASH", "name": "TRASH"},
            "Label_1": {"id": "Label_1", "name": "Receipts"},
        }
    )
    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    topics: set[str] = field(default_factory=set)
    bindings: list[dict[str, Any]] = field(default_factory=list)
    subscriptions: dict[str, dict[str, Any]] = field(default_factory=dict)
    pull_queue: list[list[dict[str, Any]]] = field(default_factory=list)
    acked: list[str] = field(default_factory=list)
    watches: list[dict[str, Any]] = field(default_factory=list)
    stops: int = 0
    deleted: list[str] = field(default_factory=list)
    failures: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    raises: dict[str, Exception] = field(default_factory=dict)

    def add_message(
        self,
        subject: str,
        *,
        labels: list[str] | None = None,
        sender: str = "Alice <alice@example.com>",
        record: bool = True,
    ) -> str:
        """Add a message, recording it in history as Gmail would."""
        message_id = f"m{len(self.messages) + 1}"
        self.messages[message_id] = {
            "id": message_id,
            "threadId": f"t{message_id}",
            "labelIds": labels if labels is not None else ["INBOX", "UNREAD"],
            "snippet": f"Snippet of {subject}",
            "subject": subject,
            "sender": sender,
            "internalDate": str(1_794_000_000_000 + len(self.messages)),
        }
        self.history_id += 1
        if record:
            added = {
                "id": message_id,
                "labelIds": self.messages[message_id]["labelIds"],
            }
            self.history.append(
                {"id": str(self.history_id), "messagesAdded": [{"message": added}]}
            )
        return message_id

    def fail(self, key: str, status: int, reason: str = "backendError") -> None:
        """Make requests named key fail with a Google error body."""
        self.failures[key] = (
            status,
            {
                "error": {
                    "code": status,
                    "message": reason,
                    "errors": [{"reason": reason}],
                }
            },
        )

    def _label_view(self, label_id: str) -> dict[str, Any]:
        members = [m for m in self.messages.values() if label_id in m["labelIds"]]
        return {
            **self.labels[label_id],
            "messagesTotal": len(members),
            "messagesUnread": sum("UNREAD" in m["labelIds"] for m in members),
        }

    def _message_view(self, message: dict[str, Any], fmt: str) -> dict[str, Any]:
        view = {
            k: message[k]
            for k in ("id", "threadId", "labelIds", "snippet", "internalDate")
        }
        if fmt == "raw":
            raw = make_raw(
                message["subject"], message["sender"], f"Body of {message['subject']}"
            )
            view["raw"] = base64.urlsafe_b64encode(raw).decode().rstrip("=")
            return view
        view["payload"] = {
            "headers": [
                {"name": "Subject", "value": message["subject"]},
                {"name": "From", "value": message["sender"]},
                {"name": "Date", "value": "Sun, 15 Nov 2026 10:00:00 +0000"},
            ]
        }
        return view

    def _gmail(self, method: str, path: str, query: Any, body: Any) -> Any:
        """Answer one Gmail call, as json, None for no content, or (status, json)."""
        if method == "GET" and path == "profile":
            return {"emailAddress": self.email, "historyId": str(self.history_id)}
        if method == "GET" and path == "labels":
            return {"labels": list(self.labels.values())}
        if method == "GET" and (m := re.fullmatch(r"labels/(.+)", path)):
            if m[1] not in self.labels:
                return HTTPStatus.NOT_FOUND, {}
            return self._label_view(m[1])
        if method == "GET" and path == "messages":
            wanted = query.getall("labelIds", [])
            text = query.get("q", "")
            found = [
                {"id": m["id"], "threadId": m["threadId"]}
                for m in reversed(self.messages.values())
                if all(label in m["labelIds"] for label in wanted)
                and text.casefold() in m["subject"].casefold()
            ]
            start = int(query.get("pageToken", 0))
            end = start + int(query["maxResults"])
            page: dict[str, Any] = {"messages": found[start:end]} if found else {}
            if end < len(found):
                page["nextPageToken"] = str(end)
            return page
        if method == "GET" and (m := re.fullmatch(r"messages/([^/]+)", path)):
            if m[1] not in self.messages:
                return HTTPStatus.NOT_FOUND, {}
            return self._message_view(self.messages[m[1]], query.get("format", "full"))
        if method == "GET" and path == "history":
            start = int(query["startHistoryId"])
            if start < self.oldest_history:
                return HTTPStatus.NOT_FOUND, {}
            records = [r for r in self.history if int(r["id"]) > start]
            return {"history": records, "historyId": str(self.history_id)}
        if method == "POST" and path == "watch":
            self.watches.append(body)
            expiration = int(time.time() * 1000) + 7 * 86_400_000
            return {"historyId": str(self.history_id), "expiration": str(expiration)}
        if method == "POST" and path == "stop":
            self.stops += 1
            return None
        if method == "POST" and (m := re.fullmatch(r"messages/([^/]+)/modify", path)):
            labels = self.messages[m[1]]["labelIds"]
            labels[:] = [x for x in labels if x not in body["removeLabelIds"]] + [
                x for x in body["addLabelIds"] if x not in labels
            ]
            return {"id": m[1]}
        if method == "POST" and (m := re.fullmatch(r"messages/([^/]+)/trash", path)):
            self.messages[m[1]]["labelIds"] = ["TRASH"]
            return {"id": m[1]}
        raise AssertionError(f"unexpected Gmail call {method} {path}")

    def _pubsub(self, method: str, path: str, body: Any) -> Any:
        """Answer one Pub/Sub call."""
        name, _, verb = path.partition(":")
        conflict = (
            HTTPStatus.CONFLICT,
            {"error": {"code": 409, "status": "ALREADY_EXISTS"}},
        )
        if method == "PUT" and "/topics/" in name:
            if name in self.topics:
                return conflict
            self.topics.add(name)
            return {"name": name}
        if method == "GET" and verb == "getIamPolicy":
            policy: dict[str, Any] = {"etag": "BwX"}
            if self.bindings:
                policy["bindings"] = self.bindings
            return policy
        if method == "POST" and verb == "setIamPolicy":
            self.bindings = body["policy"]["bindings"]
            return body["policy"]
        if method == "PUT" and "/subscriptions/" in name:
            if name in self.subscriptions:
                return conflict
            self.subscriptions[name] = body
            return body
        if method == "POST" and verb == "modifyPushConfig":
            self.subscriptions[name]["pushConfig"] = body["pushConfig"]
            return {}
        if method == "POST" and verb == "pull":
            return (
                {"receivedMessages": self.pull_queue.pop(0)} if self.pull_queue else {}
            )
        if method == "POST" and verb == "acknowledge":
            self.acked += body["ackIds"]
            return {}
        if method == "DELETE":
            self.deleted.append(name)
            return None
        raise AssertionError(f"unexpected Pub/Sub call {method} {path}")

    async def handle(
        self, method: str, url: URL, data: Any
    ) -> AiohttpClientMockResponse:
        """Route one request the integration makes to Google."""
        method = method.upper()
        if (error := self.raises.get(_key(method, url))) is not None:
            return AiohttpClientMockResponse(method, url, exc=error)
        if (failure := self.failures.get(_key(method, url))) is not None:
            status, body = failure
            return AiohttpClientMockResponse(method, url, status=status, json=body)
        if url.host == "gmail.googleapis.com":
            answer = self._gmail(
                method, url.path.removeprefix(GMAIL_PREFIX), url.query, data
            )
        else:
            answer = self._pubsub(method, url.path.removeprefix("/v1/"), data)
        if answer is None:
            return AiohttpClientMockResponse(method, url, status=HTTPStatus.NO_CONTENT)
        if isinstance(answer, tuple):
            status, json = answer
            return AiohttpClientMockResponse(method, url, status=status, json=json)
        return AiohttpClientMockResponse(method, url, json=answer)


@pytest.fixture
def google(aioclient_mock: AiohttpClientMocker) -> FakeGoogle:
    """Serve Gmail and Pub/Sub from a fake holding three inbox messages, two unread."""
    fake = FakeGoogle()
    for subject in ("First", "Second", "Third"):
        fake.add_message(subject, record=False)
    fake.messages["m1"]["labelIds"] = ["INBOX"]
    pattern = re.compile(r"^https://(gmail|pubsub)\.googleapis\.com/")
    for method in ("get", "post", "put", "delete"):
        aioclient_mock.request(method, pattern, side_effect=fake.handle)
    return fake


def make_token(
    expires_in: float = 3600, access: str = ACCESS_READ_ONLY
) -> dict[str, Any]:
    """Build a stored OAuth2 token."""
    return {
        "access_token": "access-1",
        "refresh_token": "refresh-1",
        "expires_at": time.time() + expires_in,
        "expires_in": expires_in,
        "token_type": "Bearer",
        "scope": " ".join(SCOPES[access]),
    }


@pytest.fixture
def access() -> str:
    """The access level the configured account was signed in with."""
    return ACCESS_READ_ONLY


@pytest.fixture
def token_expires_in() -> float:
    """Seconds the stored token stays valid for: past every clock tick a test makes."""
    return 10 * 86400


@pytest.fixture
def config_entry(access: str, token_expires_in: float) -> MockConfigEntry:
    """A configured version 2 account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=EMAIL,
        unique_id=EMAIL,
        version=2,
        data={
            "auth_implementation": DOMAIN,
            "token": make_token(token_expires_in, access),
            CONF_EMAIL: EMAIL,
            CONF_ACCESS: access,
            CONF_PROJECT_ID: PROJECT,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
        },
        options={CONF_LABEL: "INBOX"},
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
    google: FakeGoogle,
    config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set the integration up against the fake Google."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry
