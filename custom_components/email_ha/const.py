"""Constants for the Email HA integration."""

DOMAIN = "email_ha"

CONF_FOLDER = "folder"

GMAIL_IMAP_HOST = "imap.gmail.com"
GMAIL_IMAP_PORT = 993
GMAIL_SCOPES = "https://mail.google.com/"

DEFAULT_FOLDER = "INBOX"
POLL_FETCH_COUNT = 3

# A token with less than this left is refreshed before an IDLE session opens with it.
TOKEN_MIN_VALIDITY = 600

# IMAP IDLE
IDLE_PUSH_WAIT_TIMEOUT = 10 * 60
IDLE_RECONNECT_DELAYS = [5, 10, 20, 40, 80, 120]
IDLE_FALLBACK_POLL_INTERVAL = 900
FOLDER_REFRESH_INTERVAL = 86400

# Sensor attribute keys
ATTR_SUBJECT = "subject"
ATTR_SENDER_NAME = "sender_name"
ATTR_SENDER_EMAIL = "sender_email"
ATTR_UID = "uid"
ATTR_FOLDER = "folder"

# Service names
SERVICE_QUERY_EMAILS = "query_emails"
SERVICE_ATTR_CONFIG_ENTRY_ID = "config_entry_id"
SERVICE_ATTR_FOLDER = "folder"
SERVICE_ATTR_SEARCH_CRITERIA = "search_criteria"
SERVICE_ATTR_MAX_RESULTS = "max_results"
SERVICE_ATTR_INCLUDE_FULL_BODY = "include_full_body"
SERVICE_ATTR_INCLUDE_ATTACHMENTS = "include_attachments"

EVENT_NEW_EMAIL = "email_ha_new_email"
