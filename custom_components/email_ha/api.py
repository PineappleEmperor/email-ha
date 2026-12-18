"""REST clients for the Gmail API and Cloud Pub/Sub.

No Home Assistant imports: each client takes an aiohttp session and a coroutine that
returns a valid access token, so it can be exercised without Home Assistant.
"""

from collections.abc import Awaitable, Callable
import hashlib
import json as jsonlib
from typing import Any

from aiohttp import ClientSession, ClientTimeout

GMAIL_URL = "https://gmail.googleapis.com/gmail/v1/users/me"
PUBSUB_URL = "https://pubsub.googleapis.com/v1"
GMAIL_PUBLISHER = "serviceAccount:gmail-api-push@system.gserviceaccount.com"
PUBLISHER_ROLE = "roles/pubsub.publisher"

REQUEST_TIMEOUT = ClientTimeout(total=30)
# Pub/Sub holds a synchronous pull open until messages arrive or its own deadline passes.
PULL_TIMEOUT = ClientTimeout(total=120)

_DISABLED_REASONS = {"accessNotConfigured", "SERVICE_DISABLED"}
_SCOPE_REASONS = {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}

type TokenGetter = Callable[[], Awaitable[str]]


class ApiError(Exception):
    """A Google API call failed."""

    def __init__(self, status: int, reason: str, message: str) -> None:
        """Keep the HTTP status and Google's reason."""
        super().__init__(f"{status} {reason}: {message}")
        self.status = status
        self.reason = reason


class ApiAuthError(ApiError):
    """Google refused the token, or it lacks a scope the call needs."""


class ApiDisabledError(ApiError):
    """The API is not enabled in the Google Cloud project."""


class ApiNotFoundError(ApiError):
    """The resource does not exist; for history, the start ID is too old."""


class ApiConflictError(ApiError):
    """The resource already exists."""


def _error(status: int, body: Any) -> ApiError:
    """Build the error a Google error body describes."""
    error = body.get("error", {}) if isinstance(body, dict) else {}
    if not isinstance(error, dict):
        error = {}
    message = str(error.get("message", ""))
    reasons = {
        str(e.get("reason")) for e in error.get("errors", []) if isinstance(e, dict)
    }
    reasons |= {
        str(d.get("reason")) for d in error.get("details", []) if isinstance(d, dict)
    }
    reasons.discard("None")
    reason = min(reasons) if reasons else str(error.get("status", "unknown"))
    if status == 401 or reasons & _SCOPE_REASONS:
        return ApiAuthError(status, reason, message)
    if reasons & _DISABLED_REASONS:
        return ApiDisabledError(status, reason, message)
    if status == 404:
        return ApiNotFoundError(status, reason, message)
    if status == 409:
        return ApiConflictError(status, reason, message)
    return ApiError(status, reason, message)


class _GoogleRest:
    """Authorised JSON requests to a Google REST API."""

    def __init__(self, session: ClientSession, token: TokenGetter) -> None:
        """Remember the session and the token getter."""
        self._session = session
        self._token = token

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | list[tuple[str, str]] | None = None,
        json: dict[str, Any] | None = None,
        timeout: ClientTimeout = REQUEST_TIMEOUT,
    ) -> dict[str, Any]:
        """Send one request and return its JSON body, raising ApiError on failure."""
        headers = {"Authorization": f"Bearer {await self._token()}"}
        async with self._session.request(
            method, url, params=params, json=json, headers=headers, timeout=timeout
        ) as resp:
            text = await resp.text()
            try:
                body = jsonlib.loads(text) if text.strip() else None
            except ValueError:
                body = None
            if resp.status >= 400:
                raise _error(resp.status, body)
            return body if isinstance(body, dict) else {}


class GmailClient(_GoogleRest):
    """The signed-in user's mailbox."""

    async def get_profile(self) -> dict[str, Any]:
        """Return the address and the current history ID."""
        return await self._request("GET", f"{GMAIL_URL}/profile")

    async def list_labels(self) -> list[dict[str, Any]]:
        """Return every label on the account."""
        labels: list[dict[str, Any]] = (
            await self._request("GET", f"{GMAIL_URL}/labels")
        ).get("labels", [])
        return labels

    async def get_label(self, label_id: str) -> dict[str, Any]:
        """Return one label with its message counts."""
        return await self._request("GET", f"{GMAIL_URL}/labels/{label_id}")

    async def list_messages(
        self,
        *,
        label_ids: list[str] | None = None,
        query: str | None = None,
        max_results: int,
        page_token: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Return one page of message IDs, newest first, and the next page's token."""
        params: list[tuple[str, str]] = [("maxResults", str(max_results))]
        params += [("labelIds", label_id) for label_id in label_ids or []]
        if query:
            params.append(("q", query))
        if page_token:
            params.append(("pageToken", page_token))
        body = await self._request("GET", f"{GMAIL_URL}/messages", params=params)
        messages: list[dict[str, Any]] = body.get("messages", [])
        next_page = body.get("nextPageToken")
        return messages, str(next_page) if next_page else None

    async def get_message(
        self, message_id: str, *, fmt: str = "metadata"
    ) -> dict[str, Any]:
        """Return one message, as metadata headers or as the raw RFC 822 bytes."""
        params: list[tuple[str, str]] = [("format", fmt)]
        if fmt == "metadata":
            params += [
                ("metadataHeaders", name) for name in ("Subject", "From", "Date")
            ]
        return await self._request(
            "GET", f"{GMAIL_URL}/messages/{message_id}", params=params
        )

    async def list_history(
        self, start_history_id: str, label_id: str
    ) -> tuple[list[dict[str, Any]], str]:
        """Return every history record since start_history_id, and the latest history ID."""
        records: list[dict[str, Any]] = []
        page_token: str | None = None
        latest = start_history_id
        while True:
            params = [
                ("startHistoryId", start_history_id),
                ("labelId", label_id),
                ("historyTypes", "messageAdded"),
            ]
            if page_token:
                params.append(("pageToken", page_token))
            page = await self._request("GET", f"{GMAIL_URL}/history", params=params)
            records += page.get("history", [])
            latest = str(page.get("historyId", latest))
            if not (page_token := page.get("nextPageToken")):
                return records, latest

    async def watch(self, topic: str, label_ids: list[str]) -> dict[str, Any]:
        """Ask Gmail to publish changes to the labels on the topic."""
        return await self._request(
            "POST",
            f"{GMAIL_URL}/watch",
            json={
                "topicName": topic,
                "labelIds": label_ids,
                "labelFilterBehavior": "include",
            },
        )

    async def stop(self) -> None:
        """Stop publishing changes."""
        await self._request("POST", f"{GMAIL_URL}/stop")

    async def modify_message(
        self,
        message_id: str,
        *,
        add: list[str] | None = None,
        remove: list[str] | None = None,
    ) -> None:
        """Add and remove labels on one message."""
        await self._request(
            "POST",
            f"{GMAIL_URL}/messages/{message_id}/modify",
            json={"addLabelIds": add or [], "removeLabelIds": remove or []},
        )

    async def trash_message(self, message_id: str) -> None:
        """Move one message to the trash."""
        await self._request("POST", f"{GMAIL_URL}/messages/{message_id}/trash")


class PubSubClient(_GoogleRest):
    """The topic and subscription Gmail publishes through, in one project."""

    def __init__(
        self, session: ClientSession, token: TokenGetter, project_id: str
    ) -> None:
        """Remember the project."""
        super().__init__(session, token)
        self.project_id = project_id

    def topic_path(self, topic: str) -> str:
        """Return the topic's full name."""
        return f"projects/{self.project_id}/topics/{topic}"

    def subscription_path(self, subscription: str) -> str:
        """Return the subscription's full name."""
        return f"projects/{self.project_id}/subscriptions/{subscription}"

    async def ensure_topic(self, topic: str) -> None:
        """Create the topic unless it exists."""
        try:
            await self._request(
                "PUT", f"{PUBSUB_URL}/{self.topic_path(topic)}", json={}
            )
        except ApiConflictError:
            return

    async def ensure_gmail_publisher(self, topic: str) -> None:
        """Let Gmail publish to the topic, keeping every other binding."""
        url = f"{PUBSUB_URL}/{self.topic_path(topic)}"
        policy = await self._request("GET", f"{url}:getIamPolicy")
        bindings: list[dict[str, Any]] = policy.get("bindings", [])
        for binding in bindings:
            if binding.get("role") == PUBLISHER_ROLE:
                if GMAIL_PUBLISHER in binding.get("members", []):
                    return
                binding.setdefault("members", []).append(GMAIL_PUBLISHER)
                break
        else:
            bindings.append({"role": PUBLISHER_ROLE, "members": [GMAIL_PUBLISHER]})
        await self._request(
            "POST",
            f"{url}:setIamPolicy",
            json={"policy": {**policy, "bindings": bindings}},
        )

    async def ensure_subscription(
        self, subscription: str, topic: str, push_endpoint: str | None
    ) -> None:
        """Create the subscription, or point an existing one at push_endpoint or at pull."""
        url = f"{PUBSUB_URL}/{self.subscription_path(subscription)}"
        push_config = {"pushEndpoint": push_endpoint} if push_endpoint else {}
        try:
            await self._request(
                "PUT",
                url,
                json={
                    "topic": self.topic_path(topic),
                    "pushConfig": push_config,
                    "ackDeadlineSeconds": 30,
                },
            )
        except ApiConflictError:
            await self._request(
                "POST", f"{url}:modifyPushConfig", json={"pushConfig": push_config}
            )

    async def pull(
        self, subscription: str, max_messages: int = 10
    ) -> list[dict[str, Any]]:
        """Wait for messages on a pull subscription and return them."""
        body = await self._request(
            "POST",
            f"{PUBSUB_URL}/{self.subscription_path(subscription)}:pull",
            json={"maxMessages": max_messages},
            timeout=PULL_TIMEOUT,
        )
        received: list[dict[str, Any]] = body.get("receivedMessages", [])
        return received

    async def acknowledge(self, subscription: str, ack_ids: list[str]) -> None:
        """Acknowledge pulled messages so they are not delivered again."""
        await self._request(
            "POST",
            f"{PUBSUB_URL}/{self.subscription_path(subscription)}:acknowledge",
            json={"ackIds": ack_ids},
        )

    async def delete(self, subscription: str, topic: str) -> None:
        """Delete the subscription, then the topic; either may already be gone."""
        for path in (self.subscription_path(subscription), self.topic_path(topic)):
            try:
                await self._request("DELETE", f"{PUBSUB_URL}/{path}")
            except ApiNotFoundError:
                continue


def resource_names(email: str) -> tuple[str, str]:
    """Return the topic and subscription names for an account, free of its address."""
    digest = hashlib.sha256(email.casefold().encode()).hexdigest()[:12]
    return f"email-ha-{digest}", f"email-ha-{digest}-sub"
