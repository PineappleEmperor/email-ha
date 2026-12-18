"""Unit tests for the email parser."""

from email.message import EmailMessage

from custom_components.email_ha.imap_client import parse_email_bytes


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
    parsed = parse_email_bytes(_multipart(), "7")
    assert parsed == {
        "uid": "7",
        "subject": "Élèonore",
        "sender_name": "Bob Example",
        "sender_email": "bob@example.com",
        "date": "2026-11-15T10:00:00+00:00",
    }


def test_bodies_extracted() -> None:
    """The plain and HTML parts come back when asked for."""
    parsed = parse_email_bytes(_multipart(), "7", include_full_body=True)
    assert parsed["body_text"] == "Plain text part"
    assert parsed["body_html"] == "<p>HTML part</p>"
    assert parsed["body_text_derived_from_html"] is False


def test_attachments_extracted() -> None:
    """Attachments come back base64-encoded with their metadata."""
    parsed = parse_email_bytes(_multipart(), "7", include_attachments=True)
    assert parsed["attachments"] == [
        {
            "filename": "bill.pdf",
            "content_type": "application/pdf",
            "size": 7,
            "data": "UERGREFUQQ==",
        }
    ]


def test_bad_date_kept_as_text() -> None:
    """A date that does not parse is passed through as written."""
    raw = b"Subject: Odd\r\nDate: not a date\r\n\r\nx\r\n"
    assert parse_email_bytes(raw, "1")["date"] == "not a date"


def test_single_part_html_body() -> None:
    """A message that is only HTML yields its HTML and a text approximation."""
    msg = EmailMessage()
    msg["Subject"] = "Newsletter"
    msg.set_content(
        "<html><head><style>p{}</style></head><body><h1>Hi</h1><p>One &amp; two</p>"
        "<script>x()</script></body></html>",
        subtype="html",
    )
    parsed = parse_email_bytes(msg.as_bytes(), "1", include_full_body=True)
    assert parsed["body_html"].startswith("<html>")
    assert parsed["body_text"] == "Hi\n\nOne & two"
    assert parsed["body_text_derived_from_html"] is True


def test_single_part_text_body() -> None:
    """A message that is only plain text has no HTML."""
    msg = EmailMessage()
    msg["Subject"] = "Plain"
    msg.set_content("Just text")
    parsed = parse_email_bytes(msg.as_bytes(), "1", include_full_body=True)
    assert parsed["body_text"] == "Just text"
    assert parsed["body_html"] == ""
    assert parsed["body_text_derived_from_html"] is False
