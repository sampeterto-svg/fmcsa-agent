#!/usr/bin/env python3
"""Check the FMCSA "Daily FMCSA Publications" lists, download new PDFs,
and collect carrier email addresses for all carriers in the lists.

Usage:
    python3 fmcsa_agent.py              # normal run (last 8 days)
    python3 fmcsa_agent.py --refresh    # also retry old carriers with no email
    python3 fmcsa_agent.py --days 30    # check the last N days (backfill)
"""

from __future__ import annotations

import base64
import csv
import json
import os
import socket
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

socket.setdefaulttimeout(15)

try:
    from pypdf import PdfReader
except ImportError:  # the download step still works without pypdf
    PdfReader = None

API_URL = "https://motus.dot.gov/api/report/getSignedUrlByTypeAndDateRange"
CENSUS_URL = "https://data.transportation.gov/api/v3/views/az4n-8mr2/export.csv"
EARLIEST_DATE = date(2022, 9, 27)
MAX_RANGE_DAYS = 8  # API limit, counted inclusive of both ends
CENSUS_BATCH = 100
SHEET_WEBHOOK_ENV = "GOOGLE_SHEET_WEBHOOK_URL"

# (JSON key in the API response, short type name, human readable label)
TYPES = (
    (
        "Register",
        "REGISTER",
        "FMCSA Daily Register",
    ),
    (
        "Bff",
        "BFF",
        "Broker & Freight Forwarder: Financial Security Notices (Cancellation/Discontinuance)",
    ),
)

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "seen.json"
DOWNLOADS_DIR = HERE / "downloads"
EMAILS_FILE = HERE / "emails.csv"
EMAIL_FIELDS = ("list_type", "list_date", "usdot_number", "legal_name", "email")

PDF_NAME_RE = re.compile(r"^(REGISTER|BFF)(\d{4})(\d{2})(\d{2})\.pdf$")
# Register table row: USDOT number, name, filing date (in layout mode)
REGISTER_ROW_RE = re.compile(
    r"(?m)^\s*(\d{1,8})\s+(.{2,60}?)\s{2,}\d{2}/\d{2}/\d{4}\b"
)
# BFF notice: "En<ligature>ty: NAME" then "USDOT Number: N"
BFF_ENTITY_RE = re.compile(
    r"En\w{0,3}ty:\s*(.+?)\s*\n\s*USDOT Number:\s*(\d{1,8})\b"
)
BFF_USDOT_RE = re.compile(r"USDOT Number:\s*(\d{1,8})\b")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------- download step


def fetch_publications(start: date, end: date) -> dict:
    url = f"{API_URL}/REGISTER,BFF/{start.isoformat()}/{end.isoformat()}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def load_seen() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Error: cannot read state file {STATE_FILE}: {exc}")
    if isinstance(data, dict):
        data = data.get("seen", [])
    return set(data) if isinstance(data, list) else set()


def save_seen(seen: set[str]) -> None:
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(sorted(seen), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def pdf_name(url: str, kind: str, day: str) -> str:
    """File name from the signed URL, with a safe fallback."""
    path = url.split("?", 1)[0]
    name = os.path.basename(path)
    if not name.lower().endswith(".pdf"):
        name = f"{kind}{day.replace('-', '')}.pdf"
    return name


def download(url: str, dest: Path) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": "fmcsa-agent/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = resp.read()
    if not data.startswith(b"%PDF"):
        raise ValueError("response is not a PDF file")
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return len(data)


# ------------------------------------------------------------- email step


def pdf_text(path: Path) -> str:
    reader = PdfReader(str(path))
    try:
        return "\n".join(
            (page.extract_text(extraction_mode="layout") or "") for page in reader.pages
        )
    except TypeError:  # older pypdf without layout mode
        return "\n".join((page.extract_text() or "") for page in reader.pages)


def extract_carriers(path: Path, kind: str) -> list[tuple[str, str]]:
    """Return [(usdot, name), ...] in file order, duplicates removed."""
    text = pdf_text(path)
    if kind == "REGISTER":
        pairs = [(m.group(1), " ".join(m.group(2).split())) for m in REGISTER_ROW_RE.finditer(text)]
    else:
        pairs = [(m.group(2), " ".join(m.group(1).split())) for m in BFF_ENTITY_RE.finditer(text)]
        if not pairs:
            pairs = [(m.group(1), "") for m in BFF_USDOT_RE.finditer(text)]
    seen: set[str] = set()
    out = []
    for usdot, name in pairs:
        if usdot not in seen:
            seen.add(usdot)
            out.append((usdot, name))
    return out


def census_request(url: str, retries: int = 2, timeout: int = 150) -> list:
    """GET a SODA3 census export (CSV) and return rows as dicts with lowercase keys."""
    headers = {"User-Agent": "fmcsa-agent/1.0", "Accept": "text/csv"}
    token = (os.environ.get("SOCRATA_APP_TOKEN") or "").strip()
    if token:
        headers["X-App-Token"] = token
    key_id = (os.environ.get("SOCRATA_API_KEY_ID") or "").strip()
    key_secret = (os.environ.get("SOCRATA_API_KEY_SECRET") or "").strip()
    if key_id and key_secret:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{key_id}:{key_secret}".encode()).decode()
    delay = 5
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8-sig", errors="replace")
            reader = csv.DictReader(text.splitlines())
            return [{(k or "").strip().lower(): v for k, v in row.items()} for row in reader]
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == retries:
                raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == retries:
                raise
        time.sleep(delay)
        delay = min(delay * 2, 20)
    return []


def lookup_census(usdots: list[str]) -> dict[str, dict]:
    """Look up carriers in the FMCSA Company Census File via the SODA3 export endpoint."""
    result: dict[str, dict] = {}
    ids = sorted(set(usdots))
    batches = 0
    ok = 0
    failed = 0
    last_error: Exception | None = None
    print(f"Looking up {len(ids)} carrier(s) in the FMCSA census file ...")

    def fetch_chunk(chunk: list[str]) -> list:
        query = "SELECT dot_number, email_address WHERE dot_number IN (" + ",".join(f"'{x}'" for x in chunk) + ")"
        url = CENSUS_URL + "?" + urllib.parse.urlencode({"query": query})
        try:
            return census_request(url)
        except urllib.error.HTTPError as exc:
            if exc.code == 400 and len(chunk) > 10:
                mid = len(chunk) // 2
                return fetch_chunk(chunk[:mid]) + fetch_chunk(chunk[mid:])
            raise

    for i in range(0, len(ids), CENSUS_BATCH):
        chunk = ids[i : i + CENSUS_BATCH]
        batches += 1
        try:
            records = fetch_chunk(chunk)
        except Exception as exc:
            failed += 1
            last_error = exc
            print(f"Warning: census batch {batches} failed: {exc}", file=sys.stderr)
            continue
        ok += 1
        for rec in records:
            dot = str(rec.get("dot_number", ""))
            if dot:
                result[dot] = rec
    if failed and not ok:
        raise last_error if last_error else RuntimeError("all census batches failed")
    if failed:
        print(
            f"Warning: {failed} of {batches} census batch(es) failed; those emails are retried on the next run.",
            file=sys.stderr,
        )
    return result


def load_email_rows() -> dict[tuple[str, str, str], dict]:
    rows: dict[tuple[str, str, str], dict] = {}
    if not EMAILS_FILE.exists():
        return rows
    try:
        with EMAILS_FILE.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                key = (r["list_type"], r["list_date"], r["usdot_number"])
                rows[key] = {
                    "type": key[0],
                    "date": key[1],
                    "usdot": key[2],
                    "legal_name": r.get("legal_name", ""),
                    "email": r.get("email", ""),
                }
    except (OSError, KeyError, csv.Error) as exc:
        raise SystemExit(f"Error: cannot read {EMAILS_FILE}: {exc}")
    return rows


def save_email_rows(rows: dict[tuple[str, str, str], dict]) -> None:
    tmp = EMAILS_FILE.with_name(EMAILS_FILE.name + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=EMAIL_FIELDS)
        w.writeheader()
        for key in sorted(rows, key=lambda k: (k[1], k[0], int(k[2]) if k[2].isdigit() else 0)):
            r = rows[key]
            w.writerow(
                {
                    "list_type": r["type"],
                    "list_date": r["date"],
                    "usdot_number": r["usdot"],
                    "legal_name": r["legal_name"],
                    "email": r["email"],
                }
            )
    os.replace(tmp, EMAILS_FILE)


def push_to_sheet(rows: dict[tuple[str, str, str], dict], webhook_url: str) -> int:
    """Send all carrier rows to a Google Apps Script web app that writes the sheet."""
    data = [
        [
            r["type"],
            r["date"],
            r["usdot"],
            r["legal_name"],
            r["email"],
        ]
        for key, r in sorted(
            rows.items(), key=lambda kv: (kv[0][1], kv[0][0], int(kv[0][2]) if kv[0][2].isdigit() else 0)
        )
    ]
    body = json.dumps({"rows": data}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "fmcsa-agent/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    try:
        info = json.loads(text)
    except json.JSONDecodeError:
        info = {}
    if not info.get("ok"):
        raise RuntimeError(f"unexpected response: {text[:200]}")
    return int(info.get("rows", len(data)))


def process_emails(new_list_keys: set[tuple[str, str]], refresh: bool) -> int:
    """Collect carriers from all downloaded PDFs and fill emails.csv."""
    if PdfReader is None:
        print(
            "Error: the email step needs the pypdf package. Run: pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 1

    rows = load_email_rows()
    old_emails = {k: r["email"] for k, r in rows.items()}
    pdfs = sorted(DOWNLOADS_DIR.glob("*.pdf"))
    pdf_by_list: dict[tuple[str, str], list[Path]] = {}
    for pdf in pdfs:
        m = PDF_NAME_RE.match(pdf.name)
        if not m:
            continue
        kind = m.group(1)
        day = f"{m.group(2)}-{m.group(3)}-{m.group(4)}"
        pdf_by_list.setdefault((kind, day), []).append(pdf)

    parse_failed = False
    for (kind, day), files in sorted(pdf_by_list.items()):
        for pdf in files:
            try:
                carriers = extract_carriers(pdf, kind)
            except Exception as exc:
                print(f"Warning: could not read {pdf.name}: {exc}", file=sys.stderr)
                parse_failed = True
                continue
            for usdot, name in carriers:
                key = (kind, day, usdot)
                if key not in rows:
                    rows[key] = {
                        "type": kind,
                        "date": day,
                        "usdot": usdot,
                        "legal_name": name,
                        "email": "",
                    }
                elif name and not rows[key]["legal_name"]:
                    rows[key]["legal_name"] = name

    # Carriers that need a census lookup: every carrier with no email yet.
    # Each run retries all missing emails until FMCSA publishes them.
    need: set[str] = set()
    keys_by_usdot: dict[str, list[tuple[str, str, str]]] = {}
    for key, r in rows.items():
        keys_by_usdot.setdefault(r["usdot"], []).append(key)
        if r["email"]:
            continue
        need.add(r["usdot"])

    lookup_error = None
    info: dict[str, dict] = {}
    if need:
        try:
            info = lookup_census(sorted(need))
        except Exception as exc:
            lookup_error = exc

    for usdot in need:
        rec = info.get(usdot)
        if not rec:
            continue
        for key in keys_by_usdot.get(usdot, []):
            r = rows[key]
            if rec.get("legal_name"):
                r["legal_name"] = str(rec["legal_name"]).strip()
            if not r["email"] and rec.get("email_address"):
                mail = str(rec["email_address"]).strip()
                if EMAIL_RE.match(mail):
                    r["email"] = mail

    save_email_rows(rows)

    if lookup_error is not None:
        print(f"Error: could not fetch carrier emails from FMCSA data: {lookup_error}", file=sys.stderr)

    # Report rows for the lists downloaded in this run
    if new_list_keys:
        print()
        print("Carrier emails for the new lists:")
        for kind, day in sorted(new_list_keys, key=lambda x: (x[1], x[0])):
            items = [
                r for k, r in sorted(rows.items(), key=lambda kv: kv[0][2])
                if (r["type"], r["date"]) == (kind, day)
            ]
            if not items:
                continue
            have = sum(1 for r in items if r["email"])
            print(f"  {kind} {day}: {len(items)} carriers, {have} with email")
            for r in items:
                mail = r["email"] or "(no email in FMCSA data yet)"
                print(f"    {r['usdot']} | {r['legal_name']} | {mail}")

    # Mention emails filled in for lists from earlier runs
    filled_old = sum(
        1
        for k, r in rows.items()
        if r["email"]
        and not old_emails.get(k)
        and (r["type"], r["date"]) not in new_list_keys
    )
    if filled_old:
        print(f"Filled email for {filled_old} carrier(s) from earlier lists.")

    total = len(rows)
    with_email = sum(1 for r in rows.values() if r["email"])
    print()
    print(
        f"Carrier emails: {with_email} of {total} carriers have an email. "
        f"Saved to {EMAILS_FILE.name}."
    )

    sheet_rc = 0
    webhook = os.environ.get(SHEET_WEBHOOK_ENV, "").strip()
    if webhook:
        try:
            count = push_to_sheet(rows, webhook)
            print(f"Google Sheet: updated with {count} carrier rows.")
        except Exception as exc:
            print(f"Error: could not update the Google Sheet: {exc}", file=sys.stderr)
            sheet_rc = 1

    return 1 if (lookup_error is not None or parse_failed or sheet_rc) else 0


# ---------------------------------------------------------------- main


def date_chunks(start: date, end: date, size: int = MAX_RANGE_DAYS) -> list[tuple[date, date]]:
    """Split a date range into pieces of at most `size` days (inclusive)."""
    chunks = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=size - 1), end)
        chunks.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)
    return chunks


def main() -> int:
    args = sys.argv[1:]
    refresh = "--refresh" in args
    days = MAX_RANGE_DAYS
    if "--days" in args:
        try:
            days = max(1, int(args[args.index("--days") + 1]))
        except (IndexError, ValueError):
            print("Error: --days needs a number, e.g. --days 30", file=sys.stderr)
            return 1
    today = date.today()
    start = max(today - timedelta(days=days - 1), EARLIEST_DATE)
    end = today
    print(f"Checking FMCSA publications from {start} to {end} ...")

    data: dict[str, list] = {api_key: [] for api_key, _, _ in TYPES}
    fetch_failed = False
    for chunk_start, chunk_end in date_chunks(start, end):
        try:
            part = fetch_publications(chunk_start, chunk_end)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            print(
                f"Error: could not fetch the publication list for {chunk_start} to {chunk_end}: {exc}",
                file=sys.stderr,
            )
            fetch_failed = True
            continue
        for api_key in data:
            data[api_key].extend(part.get(api_key) or [])
    if fetch_failed and not any(data.values()):
        return 1

    DOWNLOADS_DIR.mkdir(exist_ok=True)
    seen = load_seen()
    new_items = []
    new_list_keys: set[tuple[str, str]] = set()
    failed = False

    for api_key, prefix, label in TYPES:
        for item in data.get(api_key) or []:
            day = item.get("date")
            url = item.get("url")
            if not day or not url:
                continue
            key = f"{prefix}:{day}"
            if key in seen:
                continue
            dest = DOWNLOADS_DIR / pdf_name(url, prefix, day)
            try:
                size = download(url, dest)
            except Exception as exc:  # keep going; this item is retried next run
                print(f"Download failed for {prefix} {day}: {exc}", file=sys.stderr)
                failed = True
                continue
            seen.add(key)
            new_list_keys.add((prefix, day))
            new_items.append(
                {"type": prefix, "label": label, "date": day, "path": dest, "bytes": size}
            )

    if new_items:
        save_seen(seen)
        new_items.sort(key=lambda x: (x["date"], x["type"]))
        print()
        print(f"{len(new_items)} new FMCSA list(s):")
        for n in new_items:
            print(f"  - {n['type']}: {n['date']}")
            print(f"    {n['label']}")
            print(f"    Saved to: {n['path'].relative_to(HERE)} ({n['bytes']:,} bytes)")
    else:
        print("No new FMCSA lists.")

    email_rc = process_emails(new_list_keys, refresh)
    return 1 if (failed or fetch_failed or email_rc) else 0


if __name__ == "__main__":
    sys.exit(main())
