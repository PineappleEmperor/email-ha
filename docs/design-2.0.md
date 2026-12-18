# Email HA 2.0: the Gmail API, pushed through Cloud Pub/Sub

Status: implemented on `feat/gmail-api`.

## Why

1.x reads Gmail over IMAP, holding an IDLE connection open and reconnecting before each
hourly token expiry. The IDLE loop has needed repeated fixes, and IMAP cannot express
Gmail's own model: labels, threads, and its search syntax. The Gmail API, notified
through Cloud Pub/Sub, replaces the long-lived connection with push messages and a
cheap "what changed since history ID X" call.

## What the user sets up in Google Cloud

One project, owned by the user, holding:

| Item | Why |
|---|---|
| Gmail API, enabled | every mailbox call |
| Cloud Pub/Sub API, enabled | the topic, the subscription, and pull |
| OAuth consent screen, External, published | refresh tokens that do not expire after 7 days |
| OAuth client, Web application, redirect `https://my.home-assistant.io/redirect/oauth` | Home Assistant's application credentials |

The integration creates everything else itself: the topic, the publisher grant for
Gmail, and the subscription. The user only enters the project ID.

## Scopes

| Access level the user picks | Scopes requested |
|---|---|
| Read only | `gmail.readonly`, `pubsub` |
| Read and modify | `gmail.modify`, `pubsub` |

`pubsub` lets the integration create and manage its own Pub/Sub resources and pull from
them. It reaches Pub/Sub in every project the user can manage. The README says so.

Changing the access level means granting consent again, so the choice sits in the
reconfigure flow, which re-runs the OAuth step.

## Config flow

1. **user**: access level (read only / read and modify), Google Cloud project ID.
2. **pick_implementation / auth**: Google sign-in with the scopes above,
   `access_type=offline`, `prompt=consent`.
3. After the token exchange, `users/me/profile` gives the address: it becomes the
   unique ID and the title, so the user never types it. A second account aborts with
   `already_configured`.
4. **label**: a dropdown of the account's labels, read with the new token, `INBOX` by
   default.
5. Before the entry is created, the integration provisions Pub/Sub (below) and calls
   `users.watch` once. Any failure shows on the form as an error the user can fix:
   Gmail API off, Pub/Sub API off, project not found, permission denied. This is
   `test-before-configure`.

**Reauth** re-runs sign-in and aborts with `wrong_account` if the profile's address is
not the entry's. **Reconfigure** changes the access level or the project, re-running
sign-in. **Options** changes the label, and the entry reloads.

## Delivery: push first, pull when push cannot reach Home Assistant

```
Gmail ──watch──▶ topic ──▶ subscription ──push──▶ HA webhook (cloudhook or external URL)
                                   └──pull────▶ HA pull loop (no public URL)
```

At setup the integration picks the delivery and records it in `entry.data`:

1. **Cloudhook**, when Home Assistant Cloud is subscribed: `cloud.async_get_or_create_cloudhook`.
2. **External URL**, when `get_url` finds an `https` external URL.
3. **Pull**, otherwise.

Push uses a Pub/Sub push subscription whose endpoint is the webhook URL. The webhook ID
is random (`webhook.async_generate_id`) and kept in `entry.data`, so the URL is secret.
The handler also checks that the body's `subscription` is this entry's subscription and
that the decoded `emailAddress` is the account's, and answers 204 straight away so
Pub/Sub does not retry.

Pull uses a pull subscription and a background task on the entry that long-polls
`subscriptions/{s}:pull`, acknowledges what it receives, and backs off on errors.

Whichever way a notification arrives, it carries only `emailAddress` and `historyId`.
It goes to the same handler, which schedules a debounced refresh.

If the delivery changes between restarts (Cloud subscription added or lapsed), the
integration rewrites the subscription's push config, or switches to pull, at setup.

### Pub/Sub resources

Named from a hash of the address, so no address appears in resource names:
`email-ha-<12 hex>` for the topic, the same with `-sub` for the subscription.

| Step | Call |
|---|---|
| topic | `PUT projects/{p}/topics/{t}`; 409 means it exists, which is fine |
| grant | `getIamPolicy`, add `roles/pubsub.publisher` for `serviceAccount:gmail-api-push@system.gserviceaccount.com` when missing, `setIamPolicy` with the etag |
| subscription | `PUT projects/{p}/subscriptions/{s}` with `pushConfig.pushEndpoint` for push, without for pull; 409 means it exists, and `modifyPushConfig` sets the delivery |

Removing the entry (`async_remove_entry`) calls `users.stop` and deletes the
subscription and the topic, best effort.

## Keeping the watch alive

`users.watch` lapses after 7 days, and Google recommends renewing it daily. The
integration calls it at setup and then every 24 hours (`async_track_time_interval`),
with `labelIds=[label]` and `labelFilterBehavior=include`. Each call returns the current
`historyId` and the expiration, which go in the diagnostics.

## Catching up

The coordinator keeps the last `historyId` it has processed in memory, and stores it in
`entry.data` at each daily watch renewal and when the entry unloads, not on every
change, to keep config-entry writes rare.

On each refresh it calls `users.history.list(startHistoryId, historyTypes=messageAdded,
labelId=label)`:

- every `messageAdded` on the label fires `email_ha_new_email`, after a `metadata` fetch
  of that message;
- the label's counts come from `users.labels.get(label)` (`messagesTotal`,
  `messagesUnread`);
- the newest three messages come from `users.messages.list(labelIds=[label],
  maxResults=3)` plus a `metadata` fetch of each.

A 404 from `history.list` means the start ID is too old: it resets to the profile's
current `historyId` and fires no events for the gap, so a long outage does not flood
automations.

The first refresh at setup takes the profile's `historyId` as its start, so existing
mail fires no events.

The coordinator keeps a 30-minute `update_interval` as a safety net in case push or pull
silently stops.

## Entities

Unique IDs keep the 1.x keys, so history carries over.

| Key | Name | State | Attributes |
|---|---|---|---|
| `unread_count` | Unread count | `messagesUnread` of the label | `label` |
| `total_count` | Total count | `messagesTotal` of the label | `label` |
| `folders` | Labels | number of labels on the account | `labels` |
| `last_email` | Last email | subject of the newest message, cut to 255 | `sender_name`, `sender_email`, `date`, `message_id`, `thread_id`, `label`, `recent_emails` |

`new_email` is an event entity (New email), as HA's docs prefer for a momentary
signal: event type `new_email`, attributes `message_id`, `thread_id`, `subject`,
`sender_name`, `sender_email`, `date`, `label`. It subscribes to the coordinator in
`async_added_to_hass`.

Emails the first refresh's catch-up finds are held by the coordinator, bus event and
entity alike, until `async_at_started`: integrations that list `email_ha` in
`dependencies` or `after_dependencies`, and automation triggers, start listening only
after this entry's setup. Once Home Assistant is running, as on a reload, they go out
at the end of `async_setup_entry`.

## Event: `email_ha_new_email`

The contract between integrations. One per message added to the label, oldest first:
`config_entry_id`, `device_id`, `email_address`, `label`, `message_id`, `thread_id`,
`subject`, `sender_name`, `sender_email`, `date`. Events are recorded, so no body,
snippet or label list: consumers fetch the body on demand with `query_emails` and
`message_id`. The coordinator registers the account's device in `_async_setup`, so
events fired by the first refresh's catch-up already carry its `device_id`.

`date`, here and everywhere else, is the Date header converted to UTC (a `-0000` zone
read as UTC), else Gmail's `internalDate`.

## Actions

All take a `device_id` (device selector filtered to `email_ha`), optional when one
account is configured.

| Action | Needs | Does |
|---|---|---|
| `query_emails` | read | `messages.list(q=…, labelIds=…, maxResults=…, pageToken=…)`, returning its `nextPageToken` as `next_page_token`; or, with `message_id`, `messages.get` for each ID, leaving out any Gmail answers 404 or 400 for. Each message is fetched as `raw` when the full body or attachments are asked for, so 1.x's parser reads it, else `metadata` |
| `mark_read`, `mark_unread` | modify | `messages.modify` removing or adding `UNREAD` |
| `archive` | modify | `messages.modify` removing `INBOX` |
| `trash` | modify | `messages.trash` |
| `modify_labels` | modify | `messages.modify` with label names resolved to IDs |

A modify action on a read-only account raises `ServiceValidationError`
(`read_only_account`).

## Code layout

| File | Holds |
|---|---|
| `api.py` | `GmailClient` and `PubSubClient` over a shared `aiohttp` session and an async token getter; typed errors `ApiAuthError`, `ApiError`, `HistoryExpiredError`; no Home Assistant imports |
| `parsing.py` | 1.x's RFC 822 parser, now reading `raw` messages, plus a parser for `metadata` payloads |
| `coordinator.py` | state, history catch-up, events, watch renewal |
| `push.py` | the delivery choice, the cloudhook, the webhook handler, the pull loop |
| `config_flow.py` | user, reauth, reconfigure, options |
| `services.py`, `sensor.py`, `diagnostics.py` | as in 1.x |
| `event.py` | the New email event entity |

`aioimaplib` leaves the requirements. Calls use `async_get_clientsession(hass)`
(`inject-websession`).

## Migrating from 1.x

Config entry version 1 becomes version 2 in `async_migrate_entry`, without network calls:

- `folder` becomes `label`: `INBOX` stays; `[Gmail]/Sent Mail`, `[Gmail]/Spam`,
  `[Gmail]/Trash`, `[Gmail]/Drafts`, `[Gmail]/Starred` and `[Gmail]/Important` map to
  `SENT`, `SPAM`, `TRASH`, `DRAFT`, `STARRED` and `IMPORTANT`; `[Gmail]/All Mail`, which
  has no label, becomes `INBOX`; any other name is kept for setup to resolve by name,
  and a label that no longer exists falls back to `INBOX` so the entry still loads;
- `access` is set to read only, and the `email` key stays.

At setup, a version-2 entry with no `project_id`, or a token without the `pubsub` scope,
raises `ConfigEntryAuthFailed` (`upgrade_required`). The reauth form then asks for the
project ID and the access level, and the user signs in once.

## Breaking changes, for the release notes

- IMAP is no longer used; the Gmail API and the Cloud Pub/Sub API must be enabled.
- One sign-in after upgrading, to grant the new scopes.
- `query_emails`: `search_criteria` (IMAP) becomes `query` (Gmail search syntax);
  `folder` becomes `label`; `config_entry_id` becomes `device_id`; each email's `uid`
  becomes `message_id`.
- The event's and the Last email sensor's `uid` becomes `message_id`; `folder` becomes
  `label`.
- Home Assistant 2026.11.1 or newer.

## Open points, checked during implementation

- Whether Gmail requires the topic to be in the OAuth client's own project. The design
  assumes it does, which is the natural setup anyway.
- Authenticated push (Pub/Sub's OIDC token on each push) is left out. The secret
  webhook URL and the body checks stand in for it, as they do for Home Assistant's
  other webhooks.
