"""Constants for the Email HA integration."""

DOMAIN = "email_ha"

CONF_ACCESS = "access"
CONF_DELIVERY = "delivery"
CONF_HISTORY_ID = "history_id"
CONF_LABEL = "label"
CONF_PROJECT_ID = "project_id"

ACCESS_READ_ONLY = "read_only"
ACCESS_MODIFY = "modify"

DELIVERY_CLOUDHOOK = "cloudhook"
DELIVERY_WEBHOOK = "webhook"
DELIVERY_PULL = "pull"

SCOPE_PUBSUB = "https://www.googleapis.com/auth/pubsub"
SCOPES = {
    ACCESS_READ_ONLY: ["https://www.googleapis.com/auth/gmail.readonly", SCOPE_PUBSUB],
    ACCESS_MODIFY: ["https://www.googleapis.com/auth/gmail.modify", SCOPE_PUBSUB],
}

DEFAULT_LABEL = "INBOX"
RECENT_COUNT = 3

# Seconds between refreshes when no notification arrives, as a safety net.
FALLBACK_INTERVAL = 30 * 60
# Gmail stops publishing after 7 days without a renewal; Google asks for one a day.
WATCH_RENEW_INTERVAL = 24 * 60 * 60
# The label list changes rarely.
LABEL_REFRESH_INTERVAL = 24 * 60 * 60
# Seconds to wait after a notification before refreshing, to fold bursts into one.
NOTIFY_COOLDOWN = 2.0
PULL_RETRY_DELAYS = [5, 10, 20, 40, 80, 120]
PULL_EMPTY_DELAY = 1.0

# 1.x IMAP folders and the system labels they map to. All Mail has no label, so it
# becomes the inbox.
IMAP_FOLDER_LABELS = {
    "INBOX": "INBOX",
    "[Gmail]/Sent Mail": "SENT",
    "[Gmail]/Spam": "SPAM",
    "[Gmail]/Trash": "TRASH",
    "[Gmail]/Bin": "TRASH",
    "[Gmail]/Drafts": "DRAFT",
    "[Gmail]/Starred": "STARRED",
    "[Gmail]/Important": "IMPORTANT",
    "[Gmail]/All Mail": "INBOX",
}

ATTR_LABEL = "label"
ATTR_MESSAGE_ID = "message_id"

SERVICE_QUERY_EMAILS = "query_emails"
SERVICE_MARK_READ = "mark_read"
SERVICE_MARK_UNREAD = "mark_unread"
SERVICE_ARCHIVE = "archive"
SERVICE_TRASH = "trash"
SERVICE_MODIFY_LABELS = "modify_labels"

ATTR_ADD_LABELS = "add_labels"
ATTR_INCLUDE_ATTACHMENTS = "include_attachments"
ATTR_INCLUDE_FULL_BODY = "include_full_body"
ATTR_MAX_RESULTS = "max_results"
ATTR_PAGE_TOKEN = "page_token"
ATTR_QUERY = "query"
ATTR_REMOVE_LABELS = "remove_labels"

EVENT_NEW_EMAIL = "email_ha_new_email"
