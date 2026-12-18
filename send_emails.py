#!/usr/bin/env python3
"""Send dispatch offer emails to carriers in emails.csv.

Each carrier gets a personalised email (legal name + USDOT number).
The template rotates on every email, so two emails in a row never use
the same wording.

Sending goes through the Google Apps Script web app (google_sheet.gs) by
default: set GOOGLE_SHEET_WEBHOOK_URL. The script sends from the Gmail
account that deployed it. SMTP (GMAIL_USER + GMAIL_APP_PASSWORD) is still
supported with --smtp.

Usage:
    python3 send_emails.py --probe            # check if the new script is live (safe, no sheet change)
    python3 send_emails.py --check            # probe + show sender account + remaining quota
    python3 send_emails.py --dry-run          # show sample emails, send nothing
    python3 send_emails.py --limit 5          # send to 5 carriers
    python3 send_emails.py                    # send up to DAILY_LIMIT carriers
    python3 send_emails.py --to you@x.com     # send one test email

Environment variables:
    GOOGLE_SHEET_WEBHOOK_URL  Apps Script web app URL (email sending + sheet)
    GMAIL_USER                Gmail address for SMTP mode
    GMAIL_APP_PASSWORD        Gmail app password for SMTP mode
    SENDER_NAME               display name (default: Sam)
    REPLY_TO                  reply-to address (default: dispatch@ascent-transport.com)
    DAILY_LIMIT               max emails per run (default: 400; the script also
                              stops at the Gmail daily quota)
    SEND_BATCH                emails per webhook call (default: 20)
    SEND_SLEEP                seconds between emails in SMTP mode (default: 3)
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import os
import smtplib
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

HERE = Path(__file__).resolve().parent
EMAILS_FILE = HERE / "emails.csv"
SENT_FILE = HERE / "emailed.json"

WEBHOOK_ENV = "GOOGLE_SHEET_WEBHOOK_URL"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SENDER_NAME = os.environ.get("SENDER_NAME", "Sam").strip() or "Sam"
REPLY_TO = os.environ.get("REPLY_TO", "dispatch@ascent-transport.com").strip()
DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT", "400"))
BATCH_SIZE = max(1, int(os.environ.get("SEND_BATCH", "20")))
SLEEP_SECONDS = float(os.environ.get("SEND_SLEEP", "3"))

ONBOARD_URL = "https://www.ascent-transport.com/#onboarding"
WEBSITE = "https://ascent-transport.com"
CONTACT = "dispatch@ascent-transport.com | sales@ascent-transport.com | https://ascent-transport.com"

# Each template has its own subject and body. {name} and {dot} are filled per row.
TEMPLATES = [
    {
        "subject": "Quick question about {name}'s trucks",
        "body": (
            "Hi Owner,\n\n"
            "I came across {name} (USDOT {dot}) and saw you run trucks. Are you open to extra loads?\n\n"
            "We are Ascent Transport Solutions. We do dispatch for carriers like yours: we find loads, "
            "negotiate rates, handle broker paperwork, and track the load. You just drive.\n\n"
            "Our fee is discussed with our sales team. No upfront fee.\n\n"
            "Dispatch/Sales contact: " + CONTACT + "\n\n"
            "If you have a truck available this week, reply with your truck type and current location. "
            "I will send you load options today.\n\n"
            "Onboard now: " + ONBOARD_URL + "\n\n"
            "Best regards,\n"
            "Sam\n"
            "Ascent Transport Solutions\n"
            + WEBSITE + "\n\n"
            "Reply STOP to opt out."
        ),
    },
    {
        "subject": "{name} — open to extra loads?",
        "body": (
            "Hi Owner,\n\n"
            "I found {name} (USDOT {dot}) in the FMCSA register and wanted to reach out.\n\n"
            "Ascent Transport Solutions helps carriers like yours find freight. We handle load sourcing, "
            "rate negotiation, broker paperwork, and tracking. You stay focused on driving.\n\n"
            "There is no upfront fee. Our fee is agreed with our sales team.\n\n"
            "Reach us: " + CONTACT + "\n\n"
            "Have a truck free this week? Reply with the truck type and your current location, "
            "and I will send load options today.\n\n"
            "Onboard now: " + ONBOARD_URL + "\n\n"
            "Best regards,\n"
            "Sam\n"
            "Ascent Transport Solutions\n"
            + WEBSITE + "\n\n"
            "Reply STOP to opt out."
        ),
    },
    {
        "subject": "Loads for {name} (USDOT {dot})",
        "body": (
            "Hello,\n\n"
            "This is Sam from Ascent Transport Solutions. I saw {name} (USDOT {dot}) and thought you "
            "might want more loads.\n\n"
            "We are a dispatch service for carriers. We find loads, negotiate rates, handle the broker "
            "paperwork, and track each load. You just drive.\n\n"
            "No upfront fee. The fee is discussed with our sales team.\n\n"
            "Contact: " + CONTACT + "\n\n"
            "If you have a truck available this week, reply with your truck type and current location. "
            "I will send load options today.\n\n"
            "Onboard now: " + ONBOARD_URL + "\n\n"
            "Best regards,\n"
            "Sam\n"
            "Ascent Transport Solutions\n"
            + WEBSITE + "\n\n"
            "Reply STOP to opt out."
        ),
    },
    {
        "subject": "{name}, are your trucks busy this week?",
        "body": (
            "Hi Owner,\n\n"
            "I came across {name} (USDOT {dot}) and saw you operate trucks. Want to keep them loaded?\n\n"
            "Ascent Transport Solutions does dispatch for carriers like yours. We find loads, negotiate "
            "rates, handle broker paperwork, and track the load. You just drive.\n\n"
            "Our fee is discussed with our sales team. No upfront fee.\n\n"
            "Dispatch/Sales: " + CONTACT + "\n\n"
            "Reply with your truck type and current location if you have a truck free this week. "
            "I will send load options today.\n\n"
            "Onboard now: " + ONBOARD_URL + "\n\n"
            "Best regards,\n"
            "Sam\n"
            "Ascent Transport Solutions\n"
            + WEBSITE + "\n\n"
            "Reply STOP to opt out."
        ),
    },
    {
        "subject": "Dispatch help for {name}?",
        "body": (
            "Hello,\n\n"
            "I am Sam with Ascent Transport Solutions. I noticed {name} (USDOT {dot}) and wanted to ask: "
            "are you open to extra loads?\n\n"
            "We handle dispatch for carriers: finding loads, negotiating rates, broker paperwork, and "
            "load tracking. You just drive.\n\n"
            "No upfront fee. Our fee is discussed with our sales team.\n\n"
            "Dispatch/Sales contact: " + CONTACT + "\n\n"
            "If a truck is available this week, reply with the truck type and current location. "
            "I will send load options today.\n\n"
            "Onboard now: " + ONBOARD_URL + "\n\n"
            "Best regards,\n"
            "Sam\n"
            "Ascent Transport Solutions\n"
            + WEBSITE + "\n\n"
            "Reply STOP to opt out."
        ),
    },
    {
        "subject": "{name} — more loads, no upfront fee",
        "body": (
            "Hi Owner,\n\n"
            "I found {name} (USDOT {dot}) and saw you run trucks. Would more loads help?\n\n"
            "Ascent Transport Solutions provides dispatch for carriers like yours. We find loads, "
            "negotiate rates, handle broker paperwork, and track the load. You just drive.\n\n"
            "There is no upfront fee. The fee is discussed with our sales team.\n\n"
            "Contact: " + CONTACT + "\n\n"
            "If you have a truck available this week, reply with your truck type and current location. "
            "I will send load options today.\n\n"
            "Onboard now: " + ONBOARD_URL + "\n\n"
            "Best regards,\n"
            "Sam\n"
            "Ascent Transport Solutions\n"
            + WEBSITE + "\n\n"
            "Reply STOP to opt out."
        ),
    },
]


def render_html(plain: str) -> str:
    """Turn the plain body into simple HTML with an Onboard Now button."""
    esc = html.escape(plain)
    button = (
        '<a href="' + ONBOARD_URL + '" '
        'style="display:inline-block;padding:12px 24px;background:#0b5fff;color:#ffffff;'
        'text-decoration:none;border-radius:6px;font-weight:bold;">Onboard Now</a>'
    )
    esc = esc.replace("Onboard now: " + ONBOARD_URL, button)
    parts = esc.split("\n\n")
    body = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>" for p in parts
    )
    return (
        '<html><body style="font-family:Arial,sans-serif;font-size:14px;'
        'line-height:1.5;color:#222;">' + body + "</body></html>"
    )


def build_payload(carrier: dict, template_index: int) -> dict:
    """Return one rendered email: to, subject, text, html."""
    tpl = TEMPLATES[template_index % len(TEMPLATES)]
    name = carrier["name"]
    dot = carrier["usdot"]
    plain = tpl["body"].format(name=name, dot=dot)
    return {
        "to": carrier["email"],
        "subject": tpl["subject"].format(name=name, dot=dot),
        "text": plain,
        "html": render_html(plain),
    }


def load_carriers() -> list[dict]:
    """Read emails.csv and return one row per unique email address."""
    rows: list[dict] = []
    seen_emails: set[str] = set()
    if not EMAILS_FILE.exists():
        return rows
    with EMAILS_FILE.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            email = (r.get("email") or "").strip()
            if not email or "@" not in email:
                continue
            key = email.lower()
            if key in seen_emails:
                continue
            seen_emails.add(key)
            rows.append(
                {
                    "email": email,
                    "usdot": (r.get("usdot_number") or "").strip(),
                    "name": (r.get("legal_name") or "").strip() or "your company",
                }
            )
    return rows


def load_sent() -> dict:
    if not SENT_FILE.exists():
        return {}
    try:
        data = json.loads(SENT_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_sent(sent: dict) -> None:
    tmp = SENT_FILE.with_name(SENT_FILE.name + ".tmp")
    tmp.write_text(json.dumps(sent, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, SENT_FILE)


def post_json(url: str, payload) -> dict:
    """POST JSON to the Apps Script web app and return the parsed reply."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "fmcsa-agent/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"webhook HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"webhook unreachable: {exc.reason}") from exc
    try:
        info = json.loads(text)
    except json.JSONDecodeError:
        raise RuntimeError(f"webhook gave a non-JSON reply: {text[:200]}")
    if not isinstance(info, dict):
        raise RuntimeError(f"webhook gave an unexpected reply: {text[:200]}")
    if not info.get("ok"):
        raise RuntimeError(f"webhook error: {info.get('error', text[:200])}")
    return info


def webhook_call(url: str, payload: dict) -> dict:
    """POST a request that must succeed, or raise RuntimeError."""
    return post_json(url, payload)


def probe_script(url: str) -> str:
    """Tell which script version is live without touching the sheet.

    Sends JSON `null`. The old script reads `payload.rows` and throws before
    it clears anything. The new script reads `payload.action` and throws
    before it does anything. The error text names the property, so the two
    versions can be told apart. Returns 'new' or 'old'.
    """
    body = b"null"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "fmcsa-agent/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"webhook HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"webhook unreachable: {exc.reason}") from exc
    try:
        info = json.loads(text)
    except json.JSONDecodeError:
        raise RuntimeError(f"webhook gave a non-JSON reply: {text[:200]}")
    err = str(info.get("error", "")) if isinstance(info, dict) else ""
    if "reading 'action'" in err or 'reading "action"' in err:
        return "new"
    if "reading 'rows'" in err or 'reading "rows"' in err:
        return "old"
    raise RuntimeError(f"unexpected probe reply: {text[:200]}")


def send_via_smtp(msg: EmailMessage) -> None:
    user = os.environ.get("GMAIL_USER", "").strip()
    password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    if not user or not password:
        raise RuntimeError("Set GMAIL_USER and GMAIL_APP_PASSWORD to send emails.")
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=60) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)


def build_smtp_message(payload: dict) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = payload["subject"]
    msg["From"] = f"{SENDER_NAME} <{os.environ.get('GMAIL_USER', '').strip()}>"
    msg["To"] = payload["to"]
    msg["Reply-To"] = REPLY_TO
    msg.set_content(payload["text"])
    msg.add_alternative(payload["html"], subtype="html")
    return msg


def probe_webhook(url: str) -> int:
    """Print the live script version. Returns 0 only for the new script."""
    try:
        version = probe_script(url)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if version == "new":
        print("Script version: new (email actions are live).")
        return 0
    print(
        "Script version: OLD. The deployed web app does not have the email actions.\n"
        "In Apps Script: Deploy -> Manage deployments -> pencil -> Version: New version -> Deploy.",
        file=sys.stderr,
    )
    return 1


def check_webhook(url: str) -> int:
    """Safe check: probe first, then ask the new script for account + quota."""
    if probe_webhook(url) != 0:
        return 1
    try:
        info = webhook_call(url, {"action": "emailStatus"})
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    account = info.get("account")
    remaining = info.get("remaining")
    if not isinstance(account, str) or not account.strip() or not isinstance(remaining, int):
        print(
            "Error: the web app reply has no sender account or remaining quota. "
            "The deployed script is not the new version.",
            file=sys.stderr,
        )
        return 1
    print(f"Sender account: {account}")
    print(f"Remaining email quota today: {remaining}")
    return 0


def mark_sent(sent: dict, carrier: dict, template_index: int) -> None:
    sent[carrier["email"].lower()] = {
        "usdot": carrier["usdot"],
        "name": carrier["name"],
        "template": template_index % len(TEMPLATES),
        "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def send_webhook(url: str, batch: list[dict], sent: dict, base_index: int) -> tuple[int, int, int]:
    """Send a batch through the web app. Returns (sent, failed, remaining)."""
    total_sent = 0
    total_failed = 0
    remaining = -1
    i = 0
    while i < len(batch):
        chunk = batch[i : i + BATCH_SIZE]
        payloads = [build_payload(c, base_index + i + j) for j, c in enumerate(chunk)]
        info = webhook_call(
            url,
            {
                "action": "sendEmails",
                "emails": payloads,
                "senderName": SENDER_NAME,
                "replyTo": REPLY_TO,
            },
        )
        remaining = int(info.get("remaining", -1))
        quota_hit = False
        sent_set = {str(a).lower() for a in (info.get("sent") or [])}
        for j, carrier in enumerate(chunk):
            if carrier["email"].lower() in sent_set:
                mark_sent(sent, carrier, base_index + i + j)
                total_sent += 1
                print(
                    f"Sent {total_sent}: {carrier['email']} "
                    f"(template {(base_index + i + j) % len(TEMPLATES) + 1})"
                )
        save_sent(sent)
        for item in info.get("failed") or []:
            err = str(item.get("error", ""))
            if "quota" in err.lower():
                quota_hit = True
                continue
            total_failed += 1
            print(f"Failed for {item.get('to')}: {err}", file=sys.stderr)
        i += len(chunk)
        if quota_hit:
            if remaining >= 0:
                print(f"Gmail daily quota reached. Remaining quota: {remaining}.")
            break
    return total_sent, total_failed, remaining


def main() -> int:
    ap = argparse.ArgumentParser(description="Send dispatch offer emails to carriers.")
    ap.add_argument("--dry-run", action="store_true", help="print sample emails, send nothing")
    ap.add_argument("--limit", type=int, default=0, help="max emails to send this run")
    ap.add_argument("--to", default="", help="send one test email to this address")
    ap.add_argument("--samples", type=int, default=3, help="number of samples for --dry-run")
    ap.add_argument("--smtp", action="store_true", help="send with Gmail SMTP instead of the web app")
    ap.add_argument("--check", action="store_true", help="show sender account and remaining quota")
    ap.add_argument("--probe", action="store_true", help="check the live script version without changing the sheet")
    args = ap.parse_args()

    webhook = os.environ.get(WEBHOOK_ENV, "").strip()

    if args.probe or args.check:
        if not webhook:
            print(f"Error: set {WEBHOOK_ENV} first.", file=sys.stderr)
            return 1
        if args.probe:
            return probe_webhook(webhook)
        return check_webhook(webhook)

    use_webhook = bool(webhook) and not args.smtp
    if not args.dry_run and not use_webhook:
        if not (os.environ.get("GMAIL_USER", "").strip() and os.environ.get("GMAIL_APP_PASSWORD", "").strip()):
            print(
                f"Error: set {WEBHOOK_ENV} (Apps Script web app) or GMAIL_USER + GMAIL_APP_PASSWORD.",
                file=sys.stderr,
            )
            return 1

    carriers = load_carriers()
    sent = load_sent()

    if args.to:
        carrier = {"email": args.to, "usdot": "0000000", "name": "Test Carrier"}
        payload = build_payload(carrier, 0)
        if args.dry_run:
            print("To:", payload["to"])
            print("Subject:", payload["subject"])
            print()
            print(payload["text"])
            return 0
        if use_webhook:
            info = webhook_call(
                webhook,
                {
                    "action": "sendEmails",
                    "emails": [payload],
                    "senderName": SENDER_NAME,
                    "replyTo": REPLY_TO,
                },
            )
            if args.to.lower() in {str(a).lower() for a in (info.get("sent") or [])}:
                print(f"Test email sent to {args.to}. Remaining quota: {info.get('remaining', 'unknown')}.")
                return 0
            print(f"Test email failed: {info.get('failed')}", file=sys.stderr)
            return 1
        send_via_smtp(build_smtp_message(payload))
        print(f"Test email sent to {args.to}.")
        return 0

    pending = [c for c in carriers if c["email"].lower() not in sent]

    if args.dry_run:
        print(f"Carriers with email: {len(carriers)}")
        print(f"Already emailed: {len(sent)}")
        print(f"Pending: {len(pending)}")
        print(f"Mode: {'Apps Script web app' if use_webhook else 'Gmail SMTP'}")
        print()
        for i, c in enumerate(pending[: args.samples]):
            payload = build_payload(c, i)
            print("=" * 60)
            print("To:", payload["to"])
            print("Subject:", payload["subject"])
            print()
            print(payload["text"])
        return 0

    limit = args.limit if args.limit > 0 else DAILY_LIMIT
    batch = pending[:limit]
    if not batch:
        print("No pending carriers to email.")
        return 0

    if use_webhook:
        base_index = len(sent)
        try:
            sent_count, failed_count, remaining = send_webhook(webhook, batch, sent, base_index)
        except RuntimeError as exc:
            save_sent(sent)
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(
            f"Done. Sent {sent_count} email(s). Failed: {failed_count}. "
            f"Total emailed: {len(sent)}. Remaining quota: {remaining if remaining >= 0 else 'unknown'}."
        )
        return 0

    sent_count = 0
    for i, carrier in enumerate(batch):
        template_index = len(sent) + i
        payload = build_payload(carrier, template_index)
        try:
            send_via_smtp(build_smtp_message(payload))
        except Exception as exc:
            print(f"Failed for {carrier['email']}: {exc}", file=sys.stderr)
            save_sent(sent)
            return 1
        mark_sent(sent, carrier, template_index)
        sent_count += 1
        save_sent(sent)
        print(f"Sent {sent_count}/{len(batch)}: {carrier['email']} (template {template_index % len(TEMPLATES) + 1})")
        if i < len(batch) - 1:
            time.sleep(SLEEP_SECONDS)

    print(f"Done. Sent {sent_count} email(s). Total emailed: {len(sent)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
