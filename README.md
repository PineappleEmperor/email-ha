[![release][release-badge]][release-url]
[![commits-since-latest][commits-badge]][commits-url]
![stars][stars-badge]
![Dynamic Regex Badge][hacs-badge]
\
![build][python-badge]
![build][hassfest-badge]
![build][hacs-valid-badge]

# Email HA

Email HA connects Home Assistant to a Gmail account, signed in with Google OAuth2. It
watches one folder over IMAP, pushes changes as they arrive with IMAP IDLE, and lets
automations search the mailbox.

> [!NOTE]
> **AI assistance:** I'm a programmer; this project is built with AI (Claude, via Claude Code) for implementation, code review, and QA — under human direction, guided by my [`ha-integration`](https://github.com/PineappleEmperor/ha-skills) skill. Architecture and final review are mine; every change is human-reviewed before it merges.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=PineappleEmperor&repository=email-ha&category=integration)

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=email_ha)

---

## Features

| What | Details |
|---|---|
| **Sensors** | Unread count · Total count · Folders · Last email (sender, date and the three newest messages as attributes) |
| **Action** | `email_ha.query_emails`: run any IMAP search and get the results back as a response variable |
| **Event** | `email_ha_new_email`, fired when a new message becomes the newest in the folder |

### How data updates

The integration holds an IMAP IDLE connection open, so Gmail tells it the moment the
folder changes. Behind that it polls every 15 minutes, in case the connection drops
unnoticed. The folder list is read once a day.

---

## Prerequisites

1. Turn on IMAP in Gmail: **Settings → See all settings → Forwarding and POP/IMAP**.
2. In the [Google Cloud console](https://console.cloud.google.com/):
   - Create a project.
   - Under **Google Auth Platform**, set the audience to **External** and publish the app, so the sign-in does not expire every 7 days.
   - Create an OAuth client of type **Web application**, with the authorised redirect URI `https://my.home-assistant.io/redirect/oauth`.
   - Note the **Client ID** and **Client Secret**.

---

## Installation

1. Open the repository in your Home Assistant with the first button above, or add `https://github.com/PineappleEmperor/email-ha` as a custom repository of type **Integration**.
2. Install **Email HA** and restart Home Assistant.

---

## Configuration

1. Go to **Settings → Devices & services → Add integration** and search for **Email HA**, or use the second button above.
2. Enter the Client ID and Client Secret when asked for application credentials.
3. Enter your Gmail address and sign in with Google.
4. Choose the folder to watch, such as `INBOX`.

To watch another folder later, open the integration's **Configure** dialog.

| Setting | Meaning |
|---|---|
| Gmail address | The Google account to sign in with. |
| Folder | The IMAP folder the sensors watch, such as `INBOX` or `[Gmail]/Sent Mail`. |

---

## Sensors

| Sensor | State | Attributes |
|---|---|---|
| Unread count | Unread messages in the folder | `folder` |
| Total count | All messages in the folder | `folder` |
| Folders | Folders on the account | `folders` |
| Last email | Subject of the newest message | `sender_name`, `sender_email`, `date`, `uid`, `folder`, `recent_emails` |

---

## Action: `email_ha.query_emails`

Runs an IMAP search and returns the matches as the action's response.

```yaml
action: email_ha.query_emails
data:
  folder: INBOX
  search_criteria: "UNSEEN FROM boss@example.com"
  max_results: 5
response_variable: result
```

`result.emails` is a list, newest first, of `uid`, `subject`, `sender_name`,
`sender_email` and `date`, and `attachments` with `include_attachments`. With more than
one account, pass `config_entry_id` to choose one.

With `include_full_body` each email also carries `body_text`, `body_html` and
`body_text_derived_from_html`. When the email has no `text/plain` part, `body_text` is a
tag-stripped approximation of the HTML and `body_text_derived_from_html` is `true`: treat
that text as lossy, since formatting, links and layout are discarded.

| Goal | Criteria |
|---|---|
| All unread | `UNSEEN` |
| From a sender | `FROM user@example.com` |
| Subject contains | `SUBJECT "invoice"` |
| Since a date | `SINCE 01-May-2026` |
| Unread and from | `UNSEEN FROM boss@example.com` |

## Event: `email_ha_new_email`

Fired with `email_address`, `folder`, `uid`, `subject`, `sender_name`, `sender_email`
and `date` when a new message arrives.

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
```

---

## Removal

1. Go to **Settings → Devices & services → Email HA**, open the account's menu and choose **Delete**.
2. To stop Home Assistant reaching the account at all, remove its access at [myaccount.google.com/permissions](https://myaccount.google.com/permissions).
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
