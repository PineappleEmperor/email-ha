"""Turn Gmail's message payloads into the dictionaries events and actions return."""

import base64
import binascii
from datetime import UTC, datetime
import email
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
import logging
import re
from typing import Any, override

_LOGGER = logging.getLogger(__name__)


def _decode_header_value(value: str | None) -> str:
    """Decode RFC 2047 encoded words in an email header value."""
    if not value:
        return ""
    parts = decode_header(value)
    result = []
    for part, charset in parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(str(part))
    return "".join(result)


def _get_text_body(msg: Message, max_length: int | None = 500) -> str:
    """Extract plain-text body from an email message. Pass max_length=None for full text."""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get(
                "Content-Disposition"
            ):
                try:
                    payload = part.get_payload(decode=True)
                    if isinstance(payload, bytes):
                        charset = part.get_content_charset() or "utf-8"
                        text = payload.decode(charset, errors="replace")
                        return text if max_length is None else text[:max_length]
                except (LookupError, binascii.Error) as err:
                    _LOGGER.debug(
                        "Failed to decode multipart text body: %s: %s",
                        type(err).__name__,
                        err,
                    )
    elif msg.get_content_type() == "text/plain":
        try:
            payload = msg.get_payload(decode=True)
            if isinstance(payload, bytes):
                charset = msg.get_content_charset() or "utf-8"
                text = payload.decode(charset, errors="replace")
                return text if max_length is None else text[:max_length]
        except (LookupError, binascii.Error) as err:
            _LOGGER.debug("Failed to decode text body: %s: %s", type(err).__name__, err)
    return ""


def _get_html_body(msg: Message) -> str:
    """Extract HTML body from an email message."""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/html" and not part.get(
                "Content-Disposition"
            ):
                try:
                    payload = part.get_payload(decode=True)
                    if isinstance(payload, bytes):
                        charset = part.get_content_charset() or "utf-8"
                        return payload.decode(charset, errors="replace")
                except (LookupError, binascii.Error) as err:
                    _LOGGER.debug(
                        "Failed to decode HTML body: %s: %s", type(err).__name__, err
                    )
    elif msg.get_content_type() == "text/html":
        try:
            payload = msg.get_payload(decode=True)
            if isinstance(payload, bytes):
                charset = msg.get_content_charset() or "utf-8"
                return payload.decode(charset, errors="replace")
        except (LookupError, binascii.Error) as err:
            _LOGGER.debug("Failed to decode HTML body: %s: %s", type(err).__name__, err)
    return ""


_HTML_SKIP_TAGS = frozenset({"script", "style", "head", "title"})
_HTML_BREAK_TAGS = frozenset(
    {
        "br",
        "p",
        "div",
        "tr",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "table",
        "ul",
        "ol",
        "blockquote",
        "section",
        "article",
        "header",
        "footer",
        "hr",
        "pre",
    }
)


class _HtmlTextExtractor(HTMLParser):
    """Collect visible text from an HTML document."""

    def __init__(self) -> None:
        """Start with no text collected."""
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Skip hidden blocks; break lines at block tags."""
        if tag in _HTML_SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _HTML_BREAK_TAGS:
            self._chunks.append("\n")

    @override
    def handle_endtag(self, tag: str) -> None:
        """Close hidden blocks; break lines at block tags."""
        if tag in _HTML_SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _HTML_BREAK_TAGS:
            self._chunks.append("\n")

    @override
    def handle_data(self, data: str) -> None:
        """Keep text outside hidden blocks."""
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        """Return the collapsed visible text."""
        text = "".join(self._chunks)
        text = re.sub(r"[^\S\n]+", " ", text)
        text = re.sub(r" *\n *", "\n", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def _html_to_text(html: str) -> str:
    """Derive a plain-text approximation of an HTML body."""
    parser = _HtmlTextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except AssertionError as err:
        _LOGGER.debug("HTML-to-text extraction failed: %s: %s", type(err).__name__, err)
        return ""
    return parser.get_text()


def _get_attachments(msg: Message) -> list[dict[str, Any]]:
    """Extract attachments, and inline calendar invites, as base64 with metadata."""
    attachments: list[dict[str, Any]] = []
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        content_disposition = str(part.get("Content-Disposition", ""))
        # Invites usually carry their calendar inline, with no disposition at all.
        calendar = part.get_content_type() == "text/calendar"
        if "attachment" not in content_disposition and not calendar:
            continue
        try:
            payload = part.get_payload(decode=True)
        except (LookupError, binascii.Error) as err:
            _LOGGER.debug(
                "Failed to decode attachment payload: %s: %s", type(err).__name__, err
            )
            continue
        if not isinstance(payload, bytes):
            continue
        default_name = "invite.ics" if calendar else "attachment"
        attachments.append(
            {
                "filename": _decode_header_value(part.get_filename() or default_name),
                "content_type": part.get_content_type(),
                "charset": part.get_content_charset(),
                "size": len(payload),
                "data": base64.b64encode(payload).decode("ascii"),
            }
        )
    return attachments


def parse_email_bytes(
    raw: bytes,
    message_id: str,
    include_full_body: bool = False,
    include_attachments: bool = False,
    internal_date: str | None = None,
) -> dict[str, Any]:
    """Parse raw email bytes into a structured dictionary."""
    msg = email.message_from_bytes(raw)
    sender_name, sender_email = parseaddr(_decode_header_value(msg.get("From", "")))

    result: dict[str, Any] = {
        "message_id": message_id,
        "subject": _decode_header_value(msg.get("Subject")),
        "sender_name": sender_name,
        "sender_email": sender_email,
        "date": _date_iso(str(msg.get("Date", "")), internal_date),
    }
    if include_full_body:
        body_text = _get_text_body(msg, None).strip()
        body_html = _get_html_body(msg).strip()
        # Consumers must be able to tell a real text/plain part from a lossy
        # tag-stripped approximation of the HTML.
        derived = not body_text and bool(body_html)
        if derived:
            body_text = _html_to_text(body_html)
        result["body_text"] = body_text
        result["body_html"] = body_html
        result["body_text_derived_from_html"] = derived
    if include_attachments:
        result["attachments"] = _get_attachments(msg)
    return result


def _date_iso(date_header: str, internal_date: str | None) -> str | None:
    """Return the Date header in UTC as ISO 8601, else Gmail's received time."""
    if date_header:
        try:
            sent = parsedate_to_datetime(date_header)
        except TypeError, ValueError, IndexError:
            pass
        else:
            # A "-0000" zone parses naive; RFC 5322 reads it as UTC with no local zone.
            if sent.tzinfo is None:
                sent = sent.replace(tzinfo=UTC)
            return sent.astimezone(UTC).isoformat()
    if internal_date:
        return datetime.fromtimestamp(int(internal_date) / 1000, UTC).isoformat()
    return None


def parse_metadata(message: dict[str, Any]) -> dict[str, Any]:
    """Describe a message fetched in Gmail's metadata format."""
    headers = {
        str(h.get("name", "")).lower(): str(h.get("value", ""))
        for h in message.get("payload", {}).get("headers", [])
    }
    sender_name, sender_email = parseaddr(_decode_header_value(headers.get("from")))
    return {
        "message_id": message["id"],
        "thread_id": message.get("threadId"),
        "subject": _decode_header_value(headers.get("subject")),
        "sender_name": sender_name,
        "sender_email": sender_email,
        "date": _date_iso(headers.get("date", ""), message.get("internalDate")),
        "snippet": message.get("snippet", ""),
        "label_ids": message.get("labelIds", []),
    }


def parse_raw(
    message: dict[str, Any], *, include_full_body: bool, include_attachments: bool
) -> dict[str, Any]:
    """Describe a message fetched in Gmail's raw format, with its body when asked."""
    raw = base64.urlsafe_b64decode(message["raw"] + "=" * (-len(message["raw"]) % 4))
    parsed = parse_email_bytes(
        raw,
        message["id"],
        include_full_body=include_full_body,
        include_attachments=include_attachments,
        internal_date=message.get("internalDate"),
    )
    return {
        **parsed,
        "thread_id": message.get("threadId"),
        "snippet": message.get("snippet", ""),
        "label_ids": message.get("labelIds", []),
    }
