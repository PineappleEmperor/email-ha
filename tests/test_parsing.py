"""Unit tests for turning Gmail's payloads into dictionaries."""

import base64
from email.message import EmailMessage

import pytest

from custom_components.email_ha.parsing import (
    parse_email_bytes,
    parse_metadata,
    parse_raw,
)


def _multipart() -> bytes:
    msg = EmailMessage()
    msg["Subject"] = "=?utf-8?b?w4lsw6hvbm9yZQ==?="
    msg["From"] = '"Bob Example" <bob@example.com>'
    msg["Date"] = "Sun, 15 Nov 2026 10:00:00 +0000"
    msg.set_content("Plain text part")
    msg.add_alternative("<p>HTML part</p>", subtype="html")
    msg.add_attachment(
        b"PDFDATA", maintype="application", subtype="pdf", filename="bill.pdf"
    )
    return msg.as_bytes()


def test_headers_decoded() -> None:
    """Encoded words, the sender and the date are decoded."""
    assert parse_email_bytes(_multipart(), "m7") == {
        "message_id": "m7",
        "subject": "Élèonore",
        "sender_name": "Bob Example",
        "sender_email": "bob@example.com",
        "date": "2026-11-15T10:00:00+00:00",
    }


def test_bodies_extracted() -> None:
    """The plain and HTML parts come back when asked for."""
    parsed = parse_email_bytes(_multipart(), "m7", include_full_body=True)
    assert parsed["body_text"] == "Plain text part"
    assert parsed["body_html"] == "<p>HTML part</p>"
    assert parsed["body_text_derived_from_html"] is False


def test_attachments_extracted() -> None:
    """Attachments come back base64-encoded with their metadata."""
    parsed = parse_email_bytes(_multipart(), "m7", include_attachments=True)
    assert parsed["attachments"] == [
        {
            "filename": "bill.pdf",
            "content_type": "application/pdf",
            "charset": None,
            "size": 7,
            "data": "UERGREFUQQ==",
        }
    ]


def test_inline_calendar_returned_as_attachment() -> None:
    """An invite's inline calendar part comes back as an attachment, with its charset."""
    ics = "BEGIN:VCALENDAR\r\nMETHOD:REQUEST\r\nSUMMARY:Vet visit\r\nEND:VCALENDAR\r\n"
    msg = EmailMessage()
    msg["Subject"] = "Invitation"
    msg.set_content("You are invited")
    msg.add_alternative(ics, subtype="calendar", params={"method": "REQUEST"})
    parsed = parse_email_bytes(
        msg.as_bytes(), "m1", include_full_body=True, include_attachments=True
    )
    assert parsed["body_text"] == "You are invited"
    [invite] = parsed["attachments"]
    assert invite["filename"] == "invite.ics"
    assert invite["content_type"] == "text/calendar"
    assert invite["charset"] == "utf-8"
    assert "SUMMARY:Vet visit" in base64.b64decode(invite["data"]).decode()


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Sun, 15 Nov 2026 11:30:00 +0130", "2026-11-15T10:00:00+00:00"),
        ("Sun, 15 Nov 2026 05:00:00 -0500", "2026-11-15T10:00:00+00:00"),
        ("Sun, 15 Nov 2026 10:00:00 -0000", "2026-11-15T10:00:00+00:00"),
    ],
)
def test_date_in_utc(header: str, expected: str) -> None:
    """The Date header comes back in UTC, whatever zone the sender wrote."""
    raw = f"Subject: Odd\r\nDate: {header}\r\n\r\nx\r\n".encode()
    assert parse_email_bytes(raw, "m1")["date"] == expected


def test_bad_date_falls_back_to_received_time() -> None:
    """A date that does not parse gives way to Gmail's received time, or None."""
    raw = b"Subject: Odd\r\nDate: not a date\r\n\r\nx\r\n"
    assert parse_email_bytes(raw, "m1")["date"] is None
    assert (
        parse_email_bytes(raw, "m1", internal_date="1794000000000")["date"]
        == "2026-11-06T21:20:00+00:00"
    )


def test_single_part_html_body() -> None:
    """A message that is only HTML yields its HTML and a text approximation."""
    msg = EmailMessage()
    msg["Subject"] = "Newsletter"
    msg.set_content(
        "<html><head><style>p{}</style></head><body><h1>Hi</h1><p>One &amp; two</p>"
        "<script>x()</script></body></html>",
        subtype="html",
    )
    parsed = parse_email_bytes(msg.as_bytes(), "m1", include_full_body=True)
    assert parsed["body_html"].startswith("<html>")
    assert parsed["body_text"] == "Hi\n\nOne & two"
    assert parsed["body_text_derived_from_html"] is True


def test_single_part_text_body() -> None:
    """A message that is only plain text has no HTML."""
    msg = EmailMessage()
    msg["Subject"] = "Plain"
    msg.set_content("Just text")
    parsed = parse_email_bytes(msg.as_bytes(), "m1", include_full_body=True)
    assert parsed["body_text"] == "Just text"
    assert parsed["body_html"] == ""
    assert parsed["body_text_derived_from_html"] is False


def test_metadata() -> None:
    """A metadata payload's headers and Gmail fields are read."""
    parsed = parse_metadata(
        {
            "id": "m1",
            "threadId": "t1",
            "labelIds": ["INBOX"],
            "snippet": "Hello",
            "payload": {
                "headers": [
                    {"name": "subject", "value": "=?utf-8?q?R=C3=A9sum=C3=A9?="},
                    {"name": "FROM", "value": "Carol <carol@example.com>"},
                ]
            },
            "internalDate": "1794000000000",
        }
    )
    assert parsed == {
        "message_id": "m1",
        "thread_id": "t1",
        "subject": "Résumé",
        "sender_name": "Carol",
        "sender_email": "carol@example.com",
        "date": "2026-11-06T21:20:00+00:00",
        "snippet": "Hello",
        "label_ids": ["INBOX"],
    }


def test_metadata_without_date() -> None:
    """A message with neither a Date header nor a received time has no date."""
    assert parse_metadata({"id": "m1"})["date"] is None


def test_raw() -> None:
    """A raw payload, its base64url padding stripped, is parsed in full."""
    encoded = base64.urlsafe_b64encode(_multipart()).decode().rstrip("=")
    parsed = parse_raw(
        {"id": "m7", "threadId": "t7", "labelIds": ["INBOX"], "raw": encoded},
        include_full_body=True,
        include_attachments=False,
    )
    assert parsed["subject"] == "Élèonore"
    assert parsed["thread_id"] == "t7"
    assert parsed["label_ids"] == ["INBOX"]
    assert parsed["body_text"] == "Plain text part"
    assert "attachments" not in parsed
