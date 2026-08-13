# Configuration and security reference

## Paths

- Skill installation: normally `~/.codex/skills/smtp-mailer`
- Persistent state: `~/.codex/state/smtp-mailer`
- Account configuration: `~/.codex/state/smtp-mailer/config.json`
- User templates: `~/.codex/state/smtp-mailer/templates/<name>/`
- Built-in templates: `<skill>/assets/templates/<name>/`

Run `python scripts/mail_skill.py paths` instead of assuming expanded paths.

## Credential storage

Passwords are addressed as `codex.smtp-mailer/<profile>` and stored with native facilities:

- Windows: Credential Manager, Generic Credential; when a sandboxed process has no persistent logon session, a DPAPI-encrypted file under `credentials/` is used instead
- macOS: Keychain through `security`
- Linux: Secret Service through `secret-tool`

An environment variable can supply an ephemeral password without modifying the credential store:

- `SMTP_MAILER_PASSWORD_<PROFILE>` where non-alphanumeric profile characters become `_` and the name is uppercase
- `SMTP_MAILER_PASSWORD` as a generic fallback

Never store a password in `config.json`, a template, a command-line argument, or a repository. Redact credentials from errors and output. Rotate any credential exposed in conversation or logs.

## Security modes

- `ssl`: implicit TLS from connection start. Common ports are SMTP 465 and IMAP 993.
- `starttls`: plaintext protocol greeting followed by mandatory TLS upgrade. Common ports are SMTP 587 and IMAP 143.

Do not pair port 465 with `starttls`. Do not use SMTP port 25 for authenticated user submission unless the mail provider explicitly requires it. TLS certificates and hostnames are verified by default; do not disable verification to bypass certificate failures.

## Generic example

A typical implicit-TLS mailbox profile uses:

```text
SMTP host: mail.example.com
SMTP port: 465
SMTP security: ssl
IMAP host: mail.example.com
IMAP port: 993
IMAP security: ssl
Username: sender@example.com
```

## Configuration schema

`config.json` contains no secret:

```json
{
  "version": 1,
  "default_profile": "work",
  "profiles": {
    "work": {
      "username": "sender@example.com",
      "from_name": "Sender",
      "smtp": {
        "host": "mail.example.com",
        "port": 465,
        "security": "ssl"
      },
      "imap": {
        "host": "mail.example.com",
        "port": 993,
        "security": "ssl"
      }
    }
  }
}
```

## Diagnosis

Run `diagnose` first. It verifies certificate validation, TLS, and authentication for SMTP and IMAP without delivering a message. Interpret common failures as follows:

- DNS/connection timeout: verify hostname, firewall, and provider port policy.
- Certificate verification: install the correct CA chain or server certificate; never globally allow invalid certificates.
- Authentication failure: verify complete username, password, and enabled login mechanism.
- SMTP accepted but mail absent: inspect server queue/logs, recipient spam folder, SPF/DKIM/DMARC, PTR/rDNS, and destination reputation blocks.
- IMAP succeeds but a client shows no message: inspect the client's selected folder, refresh schedule, cached state, and IMAP path prefix.
