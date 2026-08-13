---
name: smtp-mailer
description: Configure persistent SMTP/IMAP mailbox profiles, securely store credentials, create and persist reusable text/HTML email templates, render previews, send authenticated email with attachments, diagnose connections, and verify delivery through IMAP. Use when Codex needs to configure an email account, manage an email template, compose or send an email/invitation/notification, test SMTP or IMAP, or check whether a message reached a mailbox.
---

# SMTP Mailer

Use `scripts/mail_skill.py` for every operation. Keep server settings in the state directory and credentials in the operating system's secret store. Never put passwords in `SKILL.md`, templates, shell history, generated files, or tool output.

## Locate persistent data

Run:

```powershell
python scripts/mail_skill.py paths
```

The default state directory is `~/.codex/state/smtp-mailer`. Override it only with `SMTP_MAILER_HOME`. Skill assets are upgradeable; user templates and account profiles survive skill replacement.

## Configure a mailbox

Read [references/configuration.md](references/configuration.md) before configuring a profile or troubleshooting a connection.

Create a profile without a password:

```powershell
python scripts/mail_skill.py configure --profile work --username sender@example.com --from-name "Sender" --smtp-host mail.example.com --smtp-port 465 --smtp-security ssl --imap-host mail.example.com --imap-port 993 --imap-security ssl --default
```

Then store the password interactively:

```powershell
python scripts/mail_skill.py set-password --profile work
```

Do not pass a password as a command-line argument. If no interactive terminal is available, pipe it privately to `--password-stdin`; ensure the command itself does not contain the password. Prefer a temporary environment variable over any plaintext file.

Verify authentication without sending:

```powershell
python scripts/mail_skill.py diagnose --profile work
```

## Manage templates

List built-in and user templates:

```powershell
python scripts/mail_skill.py list-templates
```

Create a persistent user template:

```powershell
python scripts/mail_skill.py init-template --name my-template
```

Or copy the built-in invitation before customizing it:

```powershell
python scripts/mail_skill.py copy-template --template invitation --as company-invitation
```

Edit the returned folder. Each template contains:

- `subject.txt`: subject line
- `text.txt`: mandatory plain-text body
- `html.html`: optional HTML body
- `defaults.json`: optional default variables

Use `{{variable_name}}` placeholders. Values inserted into HTML are escaped. Do not use placeholders to inject markup; edit `html.html` for markup changes.

Render before sending:

```powershell
python scripts/mail_skill.py render --template invitation --var recipient_name="Alex" --var event_name="Launch Night" --output preview.html
```

Open or inspect the preview when layout matters. Rendering is safe and does not contact the mail server.

## Send email

Treat sending as an external side effect. Require the user to explicitly authorize the actual message, recipients, and attachments in the current request. Resolve abbreviated or ambiguous addresses before sending. Show or summarize material template content when it was not already specified.

Only after authorization, execute:

```powershell
python scripts/mail_skill.py send --profile work --template invitation --to recipient@example.com --var recipient_name="Alex" --var event_name="Launch Night" --confirm-send
```

Add repeated `--to`, `--cc`, `--bcc`, `--var KEY=VALUE`, or `--attach PATH` arguments as needed. Never add `--confirm-send` speculatively. SMTP `accepted` means the submission server accepted responsibility; it does not prove final inbox placement.

## Verify a received message

Use IMAP only when the selected profile owns the mailbox being checked and the user authorized access:

```powershell
python scripts/mail_skill.py check-inbox --profile work --subject-contains "Launch Night" --timeout 30
```

Prefer exact `--message-id` when available. Do not expose unrelated message contents or headers.

## Report results

Report the selected profile, recipients, subject, message ID, and whether SMTP accepted or refused any recipient. Do not report passwords. Clearly distinguish submission acceptance, IMAP confirmation, and final external delivery.
