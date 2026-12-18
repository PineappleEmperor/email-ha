[![release][release-badge]][release-url]
[![commits-since-latest][commits-badge]][commits-url]
![stars][stars-badge]
![Dynamic Regex Badge][hacs-badge]
\
![build][python-badge]
![build][hassfest-badge]
![build][hacs-valid-badge]

# Email HA

Email HA connects Home Assistant to a Gmail account through the Gmail API. Gmail tells
Home Assistant the moment a watched label changes, through Google Cloud Pub/Sub, so
sensors update and automations fire within seconds of mail arriving. Actions search the
mailbox and, if you allow it, mark mail read, archive it, label it or bin it.

> [!NOTE]
> **AI assistance:** I'm a programmer; this project is built with AI (Claude, via Claude Code) for implementation, code review, and QA — under human direction, guided by my [`ha-integration`](https://github.com/PineappleEmperor/ha-skills) skill. Architecture and final review are mine; every change is human-reviewed before it merges.

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open this repository in the Home Assistant Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=PineappleEmperor&repository=email-ha&category=integration)

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=email_ha)
<!-- ha-marketplace:exclude-end -->

---

## What you can do with it

- Flash a light or send a phone notification when mail from a particular sender arrives.
- Show the unread count for a label on a dashboard.
- Archive or label a delivery notice once an automation has acted on it.
- Search the mailbox from a script, for example for the latest one-time code.

## Features

| What | Details |
|---|---|
| **Sensors** | Unread count · Total count · Labels · Last email (sender, date, message ID and the three newest messages as attributes) |
| **Event entity** | New email, which fires once for each message added to the watched label |
| **Bus event** | `email_ha_new_email`, the same signal for other integrations and automations to consume |
| **Actions** | `query_emails` searches with Gmail's own search syntax; `mark_read`, `mark_unread`, `archive`, `trash` and `modify_labels` change messages, with read-and-modify access |

### How data updates

Gmail publishes a notification to a Pub/Sub topic in your Google Cloud project whenever
the watched label changes. Home Assistant receives it in one of two ways, chosen
automatically each time it starts:

- **Push**, when Home Assistant is reachable from the internet: through Home Assistant
  Cloud if you subscribe to it, otherwise through your external `https` URL.
- **Pull**, otherwise: Home Assistant asks Pub/Sub for notifications itself.

On each notification it asks Gmail what changed since the last one, fires an event for
each new message, and refreshes the sensors. Gmail's watch lasts 7 days, so the
integration renews it every day. As a safety net it also refreshes every 30 minutes.

---

## Prerequisites: a Google Cloud project

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project
   and note its **project ID**.
2. Under **APIs & Services → Library**, enable the **Gmail API** and the **Cloud
   Pub/Sub API**.
3. Under **Google Auth Platform**:
   - **Branding**: fill in an app name and your email. Use `https://home-assistant.io`
     for the home page, privacy policy and terms links, and `home-assistant.io` as the
     authorised domain, because sign-in returns through `my.home-assistant.io`.
   - **Audience**: choose **External**, then **Publish app**, so the sign-in does not
     expire every 7 days.
   - **Clients**: create a **Web application** client with the authorised redirect URI
     `https://my.home-assistant.io/redirect/oauth`, and note its **Client ID** and
     **Client Secret**.

Pub/Sub may ask you to link a billing account. One mailbox's notifications are far
inside its free tier.

---

<!-- ha-marketplace:exclude-start -->
## Installation

1. Open the repository in your Home Assistant with the first button above, or add `https://github.com/PineappleEmperor/email-ha` as a custom repository of type **Integration**.
2. Install **Email HA** and restart Home Assistant.

---
<!-- ha-marketplace:exclude-end -->

## Configuration

1. Go to **Settings → Devices & services → Add integration** and search for **Email HA**.
2. Enter the Client ID and Client Secret when asked for application credentials.
3. Choose the access level, then sign in with Google. Google warns that the app is not
   verified, because it is your own: choose **Advanced**, then continue.
4. Enter the project ID and choose the label to watch. The integration creates its
   topic and subscription in the project, and checks that Gmail can publish to them,
   before it finishes.

| Setting | Meaning |
|---|---|
| Access | **Read only**: read mail. **Read and modify**: also lets the actions change messages. |
| Project ID | The Google Cloud project holding your OAuth client and the two enabled APIs. |
| Label | The label the sensors and the event watch, such as `INBOX` or one of your own. |

To watch another label, open the integration's **Configure** dialog. To change the
access level or the project, choose **Reconfigure**; you sign in again.

The integration asks for the `pubsub` scope so it can manage its own topic and
subscription. That scope reaches Pub/Sub in every project your Google account can
manage, so use an account whose projects you are happy for it to reach.

---

## Sensors

| Sensor | State | Attributes |
|---|---|---|
| Unread count | Unread messages with the label | `label` |
| Total count | All messages with the label | `label` |
| Labels | Labels on the account | `labels` |
| Last email | Subject of the newest message | `sender_name`, `sender_email`, `date`, `message_id`, `thread_id`, `label`, `recent_emails` |

## Event entity: New email

Each account has a New email event entity, such as `event.gmail_you_new_email`. It
fires once for each message added to the watched label, with the event type
`new_email` and the attributes `message_id`, `thread_id`, `subject`, `sender_name`,
`sender_email`, `date` and `label`.

```yaml
triggers:
  - trigger: state
    entity_id: event.gmail_you_new_email
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.sender_email == 'alerts@example.com' }}"
actions:
  - action: notify.notify
    data:
      message: "New alert: {{ trigger.to_state.attributes.subject }}"
```

## Bus event: `email_ha_new_email`

The same signal as a bus event, for other integrations and for automations that match
on its data. It is a stable contract: fired once for each message added to the watched
label, oldest first, with `config_entry_id`, `device_id`, `email_address`, `label`,
`message_id`, `thread_id`, `subject`, `sender_name`, `sender_email` and `date`.

Events and entity states are recorded, so neither carries the body or a snippet. Pass
the event's `device_id` and `message_id` to `query_emails` to read the body.

- `label` is the watched label's name, such as `INBOX` or `Receipts`. Messages added to
  other labels fire nothing.
- `date` is the email's Date header in UTC, ISO 8601 with its `+00:00` offset, or the
  time Gmail received it when that header is missing or unreadable.
- Mail that arrives while Home Assistant is stopped fires its events once it has
  started again, after every integration has set up, so integrations that depend on
  this one hear of it too. After a crash, rather than a clean stop, messages from up to
  a day before can fire a second time, so match on `message_id` where that matters.

```yaml
triggers:
  - trigger: event
    event_type: email_ha_new_email
    event_data:
      sender_email: alerts@example.com
actions:
  - action: notify.notify
    data:
      message: "New alert: {{ trigger.event.data.subject }}"
  - action: email_ha.mark_read
    data:
      message_id: "{{ trigger.event.data.message_id }}"
```

## Actions

Each action takes an optional `device_id`, the account's device, needed only when more
than one account is set up.

### `email_ha.query_emails`

Searches with Gmail's search syntax, as typed in Gmail's search box, and returns the
matches a page at a time, newest first. Or, given `message_id`, returns just those
emails.

```yaml
action: email_ha.query_emails
data:
  query: "is:unread from:boss@example.com newer_than:2d"
  max_results: 5
response_variable: result
```

```yaml
# Read the body of the email an event announced.
action: email_ha.query_emails
data:
  device_id: "{{ trigger.event.data.device_id }}"
  message_id: "{{ trigger.event.data.message_id }}"
  include_full_body: true
response_variable: result
```

| Field | Meaning |
|---|---|
| `query` | A Gmail search, such as `is:unread`, `from:x`, `subject:invoice`, `has:attachment`, `after:1734480000`. |
| `label` | Limit the search to one label, by name or ID. |
| `max_results` | The most emails to return in one page, 1 to 100. |
| `page_token` | The `next_page_token` of an earlier response, to return the page after it. Keep the same `query`, `label` and `max_results`. |
| `message_id` | Return just these emails, one ID or a list, in the order given. An ID with no message behind it is left out, not an error. Cannot be combined with `query`, `label` or `page_token`. |
| `include_full_body` | Also return `body_text`, `body_html` and `body_text_derived_from_html`. When an email has no plain-text part, `body_text` is a lossy, tag-stripped copy of the HTML and `body_text_derived_from_html` is `true`. |
| `include_attachments` | Also return `attachments`, each with `filename`, `content_type`, `charset`, `size` and `data` (base64). An invite's inline calendar part counts as one, named `invite.ics` when it has no name of its own. |

`result.emails` holds `message_id`, `thread_id`, `subject`, `sender_name`,
`sender_email`, `date`, `snippet` and `label_ids` for each email, with `date` as in the
event. `result.next_page_token` names the next page, or is `null` after the last one.

### Changing messages

These need **Read and modify** access. Each takes `message_id`, one ID or a list.

| Action | Does |
|---|---|
| `email_ha.mark_read` / `email_ha.mark_unread` | Marks the messages read or unread. |
| `email_ha.archive` | Removes the messages from the inbox. |
| `email_ha.trash` | Moves the messages to the trash. |
| `email_ha.modify_labels` | Adds `add_labels` and removes `remove_labels`, each by name or ID. |

---

## Known limitations

- Each account watches one label, and an account can be added only once.
- The new-email event fires for messages added to the watched label, not for labels
  added to existing messages.
- After an outage longer than Gmail keeps its history, about a week, the integration
  starts again from the present and fires no events for the gap.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Setup says the Gmail API or the Cloud Pub/Sub API is not enabled | Enable it in the project under **APIs & Services → Library**, wait a minute, then try again. |
| *Gmail could not publish to this project's topic* | Enter the ID of the project that holds the OAuth client you signed in with. |
| You are asked to sign in again every week | Publish the app under **Google Auth Platform → Audience**; apps in Testing lose their sign-in after 7 days. |
| The sensors change only every 30 minutes | Notifications are not arriving. Download the diagnostics from the integration's menu: `delivery` shows how they should arrive, and `watch_expiration` when Gmail's watch lapses. |

## Upgrading from 1.x

2.0 reads Gmail through the Gmail API instead of IMAP, and is a breaking release:

- Enable the Gmail API and the Cloud Pub/Sub API in your project, as above. IMAP is no
  longer used.
- After upgrading, Home Assistant asks you to sign in once more, to grant the new
  access and name your project.
- `query_emails` takes Gmail's search syntax in `query`, in place of IMAP criteria in
  `search_criteria`; `folder` becomes `label`, and `config_entry_id` becomes `device_id`.
- Each email's `uid` is now `message_id`, in the action's response, the event and the
  Last email sensor; `folder` attributes are now `label`. To read one email, pass its
  `message_id` to `query_emails` in place of `UID n` criteria.
- The bus event now fires once for every new message, where 1.x fired only for the
  newest, and it carries `config_entry_id` and `device_id`. A New email event entity
  fires alongside it.
- Every `date` is now in UTC, where 1.x kept the sender's offset.
- The watched folder carries over as its label; `[Gmail]/All Mail` becomes the inbox.
- Home Assistant 2026.11.1 or newer is needed.

---

## Removal

1. Go to **Settings → Devices & services → Email HA**, open the account's menu and
   choose **Delete**. The integration stops Gmail's watch and deletes its topic and
   subscription.
2. To stop Home Assistant reaching the account at all, remove its access at
   [myaccount.google.com/permissions](https://myaccount.google.com/permissions).
3. Uninstall the integration and restart Home Assistant.

---

<!-- Badges -->

[commits-badge]: https://img.shields.io/github/commits-since/PineappleEmperor/email-ha/latest?style=flat-square
[hacs-badge]: https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2Fhacs%2Fdefault%2Frefs%2Fheads%2Fmaster%2Fintegration&search=(%22PineappleEmperor%2Femail-ha%22)&replace=default&style=flat-square&label=hacs&link=https%3A%2F%2Fgithub.com%2Fhacs%2Fintegration
[hacs-valid-badge]: https://img.shields.io/github/actions/workflow/status/PineappleEmperor/email-ha/hacs-validate.yml?style=flat-square&label=hacs%20valid
[release-badge]: https://img.shields.io/github/v/release/PineappleEmperor/email-ha?style=flat-square
[stars-badge]: https://img.shields.io/github/stars/PineappleEmperor/email-ha?style=flat-square
[hassfest-badge]: https://img.shields.io/github/actions/workflow/status/PineappleEmperor/email-ha/hassfest-validate.yml?style=flat-square&label=hassfest
[python-badge]: https://img.shields.io/github/actions/workflow/status/PineappleEmperor/email-ha/python-validate.yml?style=flat-square&label=python

<!-- References -->

[commits-url]: https://github.com/PineappleEmperor/email-ha/commits/main/
[release-url]: https://github.com/PineappleEmperor/email-ha/releases
