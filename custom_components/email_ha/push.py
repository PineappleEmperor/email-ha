"""How Gmail's notifications reach Home Assistant: a webhook when it can, else a pull."""

import asyncio
import base64
from http import HTTPStatus
import json
import logging
from typing import Any

from aiohttp import ClientError, web
from homeassistant.components import webhook
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestBaseError
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .api import ApiAuthError, ApiError
from .const import (
    CONF_DELIVERY,
    DELIVERY_CLOUDHOOK,
    DELIVERY_PULL,
    DELIVERY_WEBHOOK,
    DOMAIN,
    PULL_EMPTY_DELAY,
    PULL_RETRY_DELAYS,
)
from .coordinator import EmailConfigEntry, GmailCoordinator

_LOGGER = logging.getLogger(__name__)


async def _async_push_url(
    hass: HomeAssistant, webhook_id: str
) -> tuple[str, str | None]:
    """Return the delivery to use and, for push, the public URL Pub/Sub posts to."""
    if "cloud" in hass.config.components:
        # Imported only once Cloud is loaded: the module pulls in camera and stream and
        # their requirements, which an install without Cloud need not have.
        from homeassistant.components import cloud  # noqa: PLC0415

        if cloud.async_active_subscription(hass):
            return DELIVERY_CLOUDHOOK, await cloud.async_get_or_create_cloudhook(
                hass, webhook_id
            )
    try:
        base = get_url(hass, allow_internal=False, allow_cloud=False, require_ssl=True)
    except NoURLAvailableError:
        return DELIVERY_PULL, None
    return DELIVERY_WEBHOOK, f"{base}{webhook.async_generate_path(webhook_id)}"


def _decode(message: dict[str, Any]) -> dict[str, Any]:
    """Decode the JSON Gmail put in a Pub/Sub message, or return {} when it is not."""
    try:
        data = json.loads(base64.b64decode(message.get("data", "")))
    except ValueError, TypeError:
        return {}
    return data if isinstance(data, dict) else {}


def _is_ours(coordinator: GmailCoordinator, data: dict[str, Any]) -> bool:
    """Return whether a notification is for this account."""
    return str(data.get("emailAddress", "")).casefold() == coordinator.email.casefold()


async def async_setup_delivery(hass: HomeAssistant, entry: EmailConfigEntry) -> None:
    """Point the subscription at Home Assistant, then listen for what it delivers."""
    coordinator = entry.runtime_data
    pubsub = coordinator.pubsub
    webhook_id: str = entry.data[CONF_WEBHOOK_ID]
    delivery, url = await _async_push_url(hass, webhook_id)
    await pubsub.ensure_topic(coordinator.topic)
    await pubsub.ensure_gmail_publisher(coordinator.topic)
    await pubsub.ensure_subscription(coordinator.subscription, coordinator.topic, url)
    if entry.data.get(CONF_DELIVERY) != delivery:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_DELIVERY: delivery}
        )
    if url is None:
        entry.async_create_background_task(
            hass, _async_pull_loop(entry), name=f"{DOMAIN}:pull:{coordinator.email}"
        )
        return
    subscription_path = pubsub.subscription_path(coordinator.subscription)

    async def _handle(
        hass: HomeAssistant, webhook_id: str, request: web.Request
    ) -> web.Response:
        """Take one push, acknowledging anything malformed so Pub/Sub does not retry it."""
        try:
            body = await request.json()
        except ValueError:
            return web.Response(status=HTTPStatus.BAD_REQUEST)
        if not isinstance(body, dict) or body.get("subscription") != subscription_path:
            return web.Response(status=HTTPStatus.NO_CONTENT)
        if _is_ours(coordinator, _decode(body.get("message") or {})):
            await coordinator.async_notify()
        return web.Response(status=HTTPStatus.NO_CONTENT)

    webhook.async_register(
        hass,
        DOMAIN,
        f"Email HA {coordinator.email}",
        webhook_id,
        _handle,
        allowed_methods=["POST"],
    )
    entry.async_on_unload(lambda: webhook.async_unregister(hass, webhook_id))


async def _async_pull_loop(entry: EmailConfigEntry) -> None:
    """Pull notifications for as long as the entry is loaded."""
    coordinator = entry.runtime_data
    pubsub = coordinator.pubsub
    attempt = 0
    while True:
        try:
            received = await pubsub.pull(coordinator.subscription)
            if received:
                await pubsub.acknowledge(
                    coordinator.subscription, [r["ackId"] for r in received]
                )
        except ApiAuthError:
            entry.async_start_reauth(coordinator.hass)
            return
        except (
            ApiError,
            ClientError,
            TimeoutError,
            OAuth2TokenRequestBaseError,
        ) as err:
            delay = PULL_RETRY_DELAYS[min(attempt, len(PULL_RETRY_DELAYS) - 1)]
            _LOGGER.debug(
                "Pull failed for %s, retrying in %ss: %s", coordinator.email, delay, err
            )
            attempt += 1
            await asyncio.sleep(delay)
            continue
        attempt = 0
        if not received:
            # An empty answer means Pub/Sub's own wait ran out; ask again shortly.
            await asyncio.sleep(PULL_EMPTY_DELAY)
            continue
        if any(_is_ours(coordinator, _decode(r.get("message", {}))) for r in received):
            await coordinator.async_notify()
