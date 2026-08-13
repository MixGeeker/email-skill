#!/usr/bin/env python3
"""Persistent SMTP/IMAP profiles, reusable templates, previews, and guarded sending."""

from __future__ import annotations

import argparse
import email.header
import getpass
import html
import imaplib
import json
import mimetypes
import os
import re
import shutil
import smtplib
import ssl
import sys
import time
from email.message import EmailMessage
from email.headerregistry import Address
from email.utils import formatdate, make_msgid
from pathlib import Path

from credential_store import CredentialStoreError, delete_password, get_password, has_password, set_password


SKILL_ROOT = Path(__file__).resolve().parent.parent
BUILTIN_TEMPLATES = SKILL_ROOT / "assets" / "templates"
TOKEN_RE = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_.-]*)\s*\}\}")


def state_root() -> Path:
    override = os.environ.get("SMTP_MAILER_HOME")
    return Path(override).expanduser() if override else Path.home() / ".codex" / "state" / "smtp-mailer"


def config_path() -> Path:
    return state_root() / "config.json"


def user_templates() -> Path:
    return state_root() / "templates"


def ensure_state() -> None:
    state_root().mkdir(parents=True, exist_ok=True)
    user_templates().mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    path = config_path()
    if not path.exists():
        return {"version": 1, "default_profile": None, "profiles": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1 or not isinstance(data.get("profiles"), dict):
        raise ValueError(f"Unsupported or invalid config: {path}")
    return data


def save_config(config: dict) -> None:
    ensure_state()
    path = config_path()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(temp, 0o600)
    temp.replace(path)


def profile_from(config: dict, name: str | None) -> tuple[str, dict]:
    selected = name or config.get("default_profile")
    if not selected:
        raise ValueError("No profile selected and no default profile is configured")
    try:
        return selected, config["profiles"][selected]
    except KeyError as exc:
        raise ValueError(f"Unknown profile: {selected}") from exc


def template_dir(name: str) -> Path:
    for base in (user_templates(), BUILTIN_TEMPLATES):
        candidate = base / name
        if candidate.is_dir():
            return candidate
    raise ValueError(f"Unknown template: {name}")


def load_template(name: str, variables: dict[str, str]) -> dict[str, str]:
    folder = template_dir(name)
    defaults_file = folder / "defaults.json"
    defaults = json.loads(defaults_file.read_text(encoding="utf-8")) if defaults_file.exists() else {}
    values = {str(k): str(v) for k, v in defaults.items()}
    values.update(variables)

    def render_file(filename: str, escape_html: bool = False, required: bool = True) -> str:
        path = folder / filename
        if not path.exists():
            if required:
                raise ValueError(f"Template is missing {filename}: {folder}")
            return ""
        source = path.read_text(encoding="utf-8")

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in values:
                raise ValueError(f"Missing template variable: {key}")
            value = values[key]
            return html.escape(value, quote=True) if escape_html else value

        return TOKEN_RE.sub(replace, source).strip()

    return {
        "subject": render_file("subject.txt"),
        "text": render_file("text.txt"),
        "html": render_file("html.html", escape_html=True, required=False),
    }


def parse_vars(items: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Template variable must be KEY=VALUE: {item}")
        key, value = item.split("=", 1)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", key):
            raise ValueError(f"Invalid template variable name: {key}")
        values[key] = value
    return values


def split_address(value: str) -> tuple[str, str]:
    value = value.strip()
    if "@" not in value or any(ch in value for ch in "\r\n"):
        raise ValueError(f"Invalid email address: {value!r}")
    local, domain = value.rsplit("@", 1)
    if not local or not domain:
        raise ValueError(f"Invalid email address: {value!r}")
    return local, domain


def build_message(profile: dict, recipients: dict[str, list[str]], rendered: dict[str, str], attachments: list[str]) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = rendered["subject"]
    username = profile["username"]
    local, domain = split_address(username)
    msg["From"] = Address(profile.get("from_name", ""), local, domain)
    if recipients["to"]:
        msg["To"] = ", ".join(recipients["to"])
    if recipients["cc"]:
        msg["Cc"] = ", ".join(recipients["cc"])
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(rendered["text"], charset="utf-8", cte="base64")
    if rendered["html"]:
        msg.add_alternative(rendered["html"], subtype="html", charset="utf-8", cte="base64")
    for item in attachments:
        path = Path(item).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"Attachment not found: {path}")
        mime, _ = mimetypes.guess_type(path.name)
        maintype, subtype = (mime or "application/octet-stream").split("/", 1)
        msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)
    return msg


def smtp_connection(settings: dict):
    context = ssl.create_default_context()
    security = settings.get("security", "ssl")
    if security == "ssl":
        return smtplib.SMTP_SSL(settings["host"], int(settings["port"]), context=context, timeout=25)
    client = smtplib.SMTP(settings["host"], int(settings["port"]), timeout=25)
    client.ehlo()
    client.starttls(context=context)
    client.ehlo()
    return client


def imap_connection(settings: dict):
    context = ssl.create_default_context()
    security = settings.get("security", "ssl")
    if security == "ssl":
        return imaplib.IMAP4_SSL(settings["host"], int(settings["port"]), ssl_context=context, timeout=25)
    client = imaplib.IMAP4(settings["host"], int(settings["port"]), timeout=25)
    client.starttls(ssl_context=context)
    return client


def cmd_paths(_: argparse.Namespace) -> None:
    print(json.dumps({
        "skill_root": str(SKILL_ROOT),
        "state_root": str(state_root()),
        "config": str(config_path()),
        "user_templates": str(user_templates()),
        "builtin_templates": str(BUILTIN_TEMPLATES),
    }, ensure_ascii=False, indent=2))


def cmd_configure(args: argparse.Namespace) -> None:
    config = load_config()
    config["profiles"][args.profile] = {
        "username": args.username,
        "from_name": args.from_name or "",
        "smtp": {"host": args.smtp_host, "port": args.smtp_port, "security": args.smtp_security},
        "imap": {"host": args.imap_host, "port": args.imap_port, "security": args.imap_security} if args.imap_host else None,
    }
    if args.default or not config.get("default_profile"):
        config["default_profile"] = args.profile
    save_config(config)
    print(json.dumps({"configured": args.profile, "default": config["default_profile"], "config": str(config_path())}, ensure_ascii=False))


def cmd_list_profiles(_: argparse.Namespace) -> None:
    config = load_config()
    rows = []
    for name, value in config["profiles"].items():
        rows.append({
            "name": name,
            "default": name == config.get("default_profile"),
            "username": value.get("username"),
            "smtp": value.get("smtp"),
            "imap": value.get("imap"),
            "credential_available": has_password(name),
        })
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def cmd_set_password(args: argparse.Namespace) -> None:
    config = load_config()
    name, profile = profile_from(config, args.profile)
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass(f"Password for {profile['username']}: ")
    set_password(name, profile["username"], password)
    print(json.dumps({"profile": name, "credential_stored": True}))


def cmd_delete_password(args: argparse.Namespace) -> None:
    config = load_config()
    name, _ = profile_from(config, args.profile)
    print(json.dumps({"profile": name, "deleted": delete_password(name)}))


def cmd_list_templates(_: argparse.Namespace) -> None:
    ensure_state()
    found: dict[str, str] = {}
    for source, base in (("built-in", BUILTIN_TEMPLATES), ("user", user_templates())):
        if base.exists():
            for child in sorted(base.iterdir()):
                if child.is_dir():
                    found[child.name] = source
    print(json.dumps([{"name": name, "source": source} for name, source in sorted(found.items())], ensure_ascii=False, indent=2))


def cmd_copy_template(args: argparse.Namespace) -> None:
    source = template_dir(args.template)
    ensure_state()
    target = user_templates() / (args.as_name or args.template)
    if target.exists():
        raise ValueError(f"Template already exists: {target}")
    shutil.copytree(source, target)
    print(json.dumps({"template": target.name, "path": str(target)}, ensure_ascii=False))


def cmd_init_template(args: argparse.Namespace) -> None:
    ensure_state()
    target = user_templates() / args.name
    if target.exists():
        raise ValueError(f"Template already exists: {target}")
    target.mkdir()
    (target / "subject.txt").write_text("Your subject for {{recipient_name}}\n", encoding="utf-8")
    (target / "text.txt").write_text("Hello {{recipient_name}},\n\nWrite the plain-text message here.\n", encoding="utf-8")
    (target / "html.html").write_text("<!doctype html><html><head><meta charset=\"UTF-8\"></head><body><p>Hello {{recipient_name}},</p><p>Write the HTML message here.</p></body></html>\n", encoding="utf-8")
    (target / "defaults.json").write_text(json.dumps({"recipient_name": "Friend"}, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"template": args.name, "path": str(target)}, ensure_ascii=False))


def cmd_render(args: argparse.Namespace) -> None:
    rendered = load_template(args.template, parse_vars(args.var))
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix.lower() in {".html", ".htm"}:
        output.write_text(rendered["html"] or f"<pre>{html.escape(rendered['text'])}</pre>", encoding="utf-8")
    else:
        output.write_text(f"Subject: {rendered['subject']}\n\n{rendered['text']}\n", encoding="utf-8")
    print(json.dumps({"template": args.template, "subject": rendered["subject"], "output": str(output)}, ensure_ascii=False))


def cmd_send(args: argparse.Namespace) -> None:
    if not args.confirm_send:
        raise ValueError("Real delivery requires --confirm-send after explicit user authorization")
    config = load_config()
    name, profile = profile_from(config, args.profile)
    recipients = {"to": args.to, "cc": args.cc, "bcc": args.bcc}
    all_recipients = args.to + args.cc + args.bcc
    if not all_recipients:
        raise ValueError("At least one recipient is required")
    for address in all_recipients:
        split_address(address)
    variables = parse_vars(args.var)
    variables.setdefault("sender_name", profile.get("from_name") or profile["username"])
    rendered = load_template(args.template, variables)
    msg = build_message(profile, recipients, rendered, args.attach)
    password = get_password(name)
    with smtp_connection(profile["smtp"]) as client:
        client.login(profile["username"], password)
        refused = client.send_message(msg, to_addrs=all_recipients)
    print(json.dumps({
        "status": "accepted" if not refused else "partially_accepted",
        "profile": name,
        "subject": rendered["subject"],
        "recipients": all_recipients,
        "message_id": msg["Message-ID"],
        "refused": {key: str(value) for key, value in refused.items()},
    }, ensure_ascii=False, indent=2))


def cmd_diagnose(args: argparse.Namespace) -> None:
    config = load_config()
    name, profile = profile_from(config, args.profile)
    password = get_password(name)
    result: dict[str, object] = {"profile": name}
    with smtp_connection(profile["smtp"]) as client:
        client.login(profile["username"], password)
        code, _ = client.noop()
        result["smtp"] = {"authenticated": True, "noop_code": code}
    if profile.get("imap"):
        client = imap_connection(profile["imap"])
        try:
            status, _ = client.login(profile["username"], password)
            status2, boxes = client.list()
            result["imap"] = {"authenticated": status == "OK", "list_status": status2, "mailbox_count": len(boxes or [])}
        finally:
            try:
                client.logout()
            except Exception:
                pass
    print(json.dumps(result, ensure_ascii=False, indent=2))


def decode_header(value: str | None) -> str:
    if not value:
        return ""
    chunks = []
    for part, charset in email.header.decode_header(value):
        chunks.append(part.decode(charset or "utf-8", errors="replace") if isinstance(part, bytes) else part)
    return "".join(chunks)


def cmd_check_inbox(args: argparse.Namespace) -> None:
    config = load_config()
    name, profile = profile_from(config, args.profile)
    if not profile.get("imap"):
        raise ValueError(f"Profile '{name}' has no IMAP settings")
    password = get_password(name)
    deadline = time.monotonic() + args.timeout
    found = None
    while time.monotonic() <= deadline:
        client = imap_connection(profile["imap"])
        try:
            client.login(profile["username"], password)
            client.select("INBOX", readonly=True)
            status, data = client.search(None, "ALL")
            ids = (data[0].split() if status == "OK" and data else [])[-100:]
            for mail_id in reversed(ids):
                status, fetched = client.fetch(mail_id, "(BODY.PEEK[HEADER.FIELDS (SUBJECT MESSAGE-ID FROM DATE)])")
                if status != "OK" or not fetched or not isinstance(fetched[0], tuple):
                    continue
                header_msg = email.message_from_bytes(fetched[0][1])
                subject = decode_header(header_msg.get("Subject"))
                message_id = header_msg.get("Message-ID", "")
                if args.subject_contains and args.subject_contains not in subject:
                    continue
                if args.message_id and args.message_id.strip() != message_id.strip():
                    continue
                found = {"imap_id": mail_id.decode(), "subject": subject, "message_id": message_id, "from": header_msg.get("From"), "date": header_msg.get("Date")}
                break
        finally:
            try:
                client.logout()
            except Exception:
                pass
        if found:
            break
        time.sleep(min(3, max(0, deadline - time.monotonic())))
    print(json.dumps({"found": bool(found), "message": found}, ensure_ascii=False, indent=2))
    if not found:
        raise SystemExit(2)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)
    p = sub.add_parser("paths"); p.set_defaults(func=cmd_paths)

    p = sub.add_parser("configure")
    p.add_argument("--profile", required=True)
    p.add_argument("--username", required=True)
    p.add_argument("--from-name", default="")
    p.add_argument("--smtp-host", required=True)
    p.add_argument("--smtp-port", type=int, default=465)
    p.add_argument("--smtp-security", choices=("ssl", "starttls"), default="ssl")
    p.add_argument("--imap-host")
    p.add_argument("--imap-port", type=int, default=993)
    p.add_argument("--imap-security", choices=("ssl", "starttls"), default="ssl")
    p.add_argument("--default", action="store_true")
    p.set_defaults(func=cmd_configure)

    p = sub.add_parser("list-profiles"); p.set_defaults(func=cmd_list_profiles)
    p = sub.add_parser("set-password"); p.add_argument("--profile"); p.add_argument("--password-stdin", action="store_true"); p.set_defaults(func=cmd_set_password)
    p = sub.add_parser("delete-password"); p.add_argument("--profile"); p.set_defaults(func=cmd_delete_password)
    p = sub.add_parser("list-templates"); p.set_defaults(func=cmd_list_templates)
    p = sub.add_parser("copy-template"); p.add_argument("--template", required=True); p.add_argument("--as", dest="as_name"); p.set_defaults(func=cmd_copy_template)
    p = sub.add_parser("init-template"); p.add_argument("--name", required=True); p.set_defaults(func=cmd_init_template)

    p = sub.add_parser("render")
    p.add_argument("--template", required=True)
    p.add_argument("--var", action="append", default=[])
    p.add_argument("--output", required=True)
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("send")
    p.add_argument("--profile")
    p.add_argument("--template", required=True)
    p.add_argument("--to", action="append", default=[])
    p.add_argument("--cc", action="append", default=[])
    p.add_argument("--bcc", action="append", default=[])
    p.add_argument("--var", action="append", default=[])
    p.add_argument("--attach", action="append", default=[])
    p.add_argument("--confirm-send", action="store_true")
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("diagnose"); p.add_argument("--profile"); p.set_defaults(func=cmd_diagnose)
    p = sub.add_parser("check-inbox")
    p.add_argument("--profile")
    query = p.add_mutually_exclusive_group(required=True)
    query.add_argument("--subject-contains")
    query.add_argument("--message-id")
    p.add_argument("--timeout", type=int, default=15)
    p.set_defaults(func=cmd_check_inbox)
    return root


def main() -> None:
    try:
        args = parser().parse_args()
        args.func(args)
    except (ValueError, OSError, smtplib.SMTPException, imaplib.IMAP4.error, CredentialStoreError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
