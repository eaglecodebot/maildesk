#!/usr/bin/env python3
"""Maildesk Outlook reader. Local, read-only dashboard backed by Microsoft Graph."""

import os
import sys
import json
import time
import random
import sqlite3
import threading
import re
import uuid
import webbrowser
from urllib.parse import quote
from datetime import datetime, timedelta, timezone
from pathlib import Path
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from math import ceil

try:
    from flask import (
        Flask, Response, render_template, request, jsonify, redirect, url_for,
        flash, g, abort
    )
    from werkzeug.serving import make_server
    import requests
except ImportError:
    print("\nMissing libraries. Run:\n    pip install flask requests\n")
    input("Press Enter to exit...")
    sys.exit(1)


if __package__:
    from .account_text import CLIENT_ID_PATTERN, SEPARATORS, account_entries
    from .verification import HTMLMail, clean_body, verification_items
else:
    from account_text import CLIENT_ID_PATTERN, SEPARATORS, account_entries
    from verification import HTMLMail, clean_body, verification_items


# ====================== CONFIG ======================
HOST = "127.0.0.1"
PORT = 8782
DB_PATH = Path(__file__).parent / "monitor.db"
DB_CONNECTION = sqlite3.Connection
PROXIES_FILE = Path(__file__).parent / "proxies.txt"
SETTINGS_FILE = Path(__file__).parent / "settings.json"

POLL_INTERVAL_MINUTES = 30
MAX_EMAILS_PER_ACCOUNT = 10
REQUEST_TIMEOUT = 15  # per network call – keep under the 20s account timeout
DEFAULT_MAX_WORKERS = 15

TOKEN_URL_V2 = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
TOKEN_URL_V1 = "https://login.microsoftonline.com/common/oauth2/token"
GRAPH = "https://graph.microsoft.com/v1.0"
IMAP_HOST = "outlook.office365.com"

app = Flask(__name__)
app.secret_key = os.urandom(32)
app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
# Large .txt imports are supported, while still preventing accidental giant uploads.
app.config["MAX_CONTENT_LENGTH"] = 128 * 1024 * 1024  # 128 MB

poller_state = {
    "running": False,
    "last_full_poll": None,
    "current_account": None,
    "progress": "Idle",
    "processed": 0,
    "total": 0,
}

sync_requested = threading.Event()
sync_stop = threading.Event()
sync_lock = threading.Lock()
pending_emails = set()
pending_modes = set()
active_accounts = set()
deferred_accounts = set()


@app.before_request
def require_loopback_request():
    if app.config.get("MAILDESK_RAILWAY"):
        return  # The Railway launcher handles hosted request and session checks.
    if request.host not in {HOST, f"{HOST}:{PORT}", "localhost", f"localhost:{PORT}"}:
        abort(403)
    origin = request.headers.get("Origin")
    if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"} or (
        origin and origin != request.host_url.rstrip("/")
    ):
        abort(403)


@app.after_request
def local_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    return response


# ====================== SETTINGS & PROXIES ======================
def load_settings():
    defaults = {"max_workers": DEFAULT_MAX_WORKERS, "poll_interval": POLL_INTERVAL_MINUTES}
    if not app.config.get("MAILDESK_RAILWAY_PUBLIC") and SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                defaults.update(data)
        except Exception:
            pass
    return defaults


def save_settings(data):
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_proxies():
    if app.config.get("MAILDESK_RAILWAY"):
        return []
    proxies = []
    if PROXIES_FILE.exists():
        with open(PROXIES_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split(":")
                if len(parts) >= 4:
                    host, port, user, password = parts[0], parts[1], parts[2], ":".join(parts[3:])
                    proxies.append({
                        "raw": line,
                        "http": f"http://{user}:{password}@{host}:{port}",
                        "https": f"http://{user}:{password}@{host}:{port}",
                    })
                elif len(parts) == 2:  # host:port only
                    host, port = parts
                    proxies.append({
                        "raw": line,
                        "http": f"http://{host}:{port}",
                        "https": f"http://{host}:{port}",
                    })
    return proxies


def save_proxies(text):
    with open(PROXIES_FILE, "w", encoding="utf-8") as f:
        f.write(text.strip() + "\n")


def get_random_proxy(proxies):
    if not proxies:
        return None
    return random.choice(proxies)


# ====================== DATABASE ======================
def connect_db(row_factory=True):
    """Open a SQLite connection tuned for large account sets and concurrent workers."""
    db = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False, factory=DB_CONNECTION)
    if row_factory:
        db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA cache_size=-2048")  # modest cache; safe even with many worker connections
    return db


def get_db():
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def close_db(e=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def trim_account_cache(db, account_id):
    db.execute("""
        DELETE FROM emails WHERE account_id = ? AND id NOT IN (
            SELECT id FROM emails WHERE account_id = ?
            ORDER BY received_at DESC, id DESC LIMIT ?
        )
    """, (account_id, account_id, MAX_EMAILS_PER_ACCOUNT))


def init_db():
    db = connect_db(row_factory=False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        password TEXT,
        refresh_token TEXT NOT NULL,
        client_id TEXT NOT NULL,
        access_token TEXT,
        token_expires_at TEXT,
        status TEXT DEFAULT 'pending',
        error_msg TEXT,
        last_check TEXT,
        last_new_count INTEGER DEFAULT 0,
        total_seen INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        enabled INTEGER DEFAULT 1,
        note TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS emails (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL,
        message_id TEXT NOT NULL,
        subject TEXT,
        from_name TEXT,
        from_address TEXT,
        received_at TEXT,
        preview TEXT,
        is_read INTEGER DEFAULT 0,
        has_attachments INTEGER DEFAULT 0,
        is_new INTEGER DEFAULT 1,
        first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(account_id, message_id),
        FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_emails_account ON emails(account_id);
    CREATE INDEX IF NOT EXISTS idx_emails_received ON emails(received_at DESC);
    CREATE INDEX IF NOT EXISTS idx_emails_new ON emails(is_new);
    CREATE INDEX IF NOT EXISTS idx_accounts_status ON accounts(status);
    CREATE INDEX IF NOT EXISTS idx_accounts_enabled ON accounts(enabled);
    CREATE INDEX IF NOT EXISTS idx_accounts_enabled_id ON accounts(enabled, id);
    """)
    # Preserve databases created by the previous reader.
    account_columns = {row[1] for row in db.execute("PRAGMA table_info(accounts)")}
    if "note" not in account_columns:
        db.execute("ALTER TABLE accounts ADD COLUMN note TEXT DEFAULT ''")
    if "credential_version" not in account_columns:
        db.execute("ALTER TABLE accounts ADD COLUMN credential_version INTEGER NOT NULL DEFAULT 0")
    email_columns = {row[1] for row in db.execute("PRAGMA table_info(emails)")}
    for column in ("verification_codes", "verification_links"):
        if column not in email_columns:
            db.execute(f"ALTER TABLE emails ADD COLUMN {column} TEXT")
    over_limit = db.execute(
        "SELECT account_id FROM emails GROUP BY account_id HAVING COUNT(*) > ?",
        (MAX_EMAILS_PER_ACCOUNT,),
    ).fetchall()
    for (account_id,) in over_limit:
        trim_account_cache(db, account_id)
    db.commit()
    db.close()


@app.context_processor
def inject_globals():
    return dict(poller=poller_state, settings=load_settings())


# ====================== ACCOUNT IMPORT / CREDENTIAL NORMALIZATION ======================
CLIENT_ID_FIELD = {
    separator: re.compile(
        rf"{re.escape(separator)}[ \t]*(?P<client_id>{CLIENT_ID_PATTERN})"
        rf"(?=$|[\s>\"'`),;\]]|{re.escape(separator)})",
        re.IGNORECASE | re.ASCII,
    )
    for separator in SEPARATORS
}


def looks_like_client_id(value: str) -> bool:
    """Microsoft OAuth application/client IDs are UUID/GUID values."""
    value = (value or "").strip()
    try:
        parsed = uuid.UUID(value)
        return str(parsed).lower() == value.lower()
    except (ValueError, AttributeError, TypeError):
        return False


def looks_like_refresh_token(value: str) -> bool:
    """Loose check only; refresh-token formats can change over time."""
    value = (value or "").strip()
    return len(value) >= 40 and not looks_like_client_id(value) and not any(char.isspace() for char in value)


def normalize_oauth_credentials(client_id: str, refresh_token: str):
    """
    Return (client_id, refresh_token, swapped).

    This repairs rows saved by older builds when a new-format line
    email|password|client_id|refresh_token was imported as if it were the
    legacy email|password|refresh_token|client_id layout.
    """
    client_id = (client_id or "").strip()
    refresh_token = (refresh_token or "").strip()
    if looks_like_refresh_token(client_id) and looks_like_client_id(refresh_token):
        return refresh_token, client_id, True
    return client_id, refresh_token, False


def outlook_accounts(text):
    for email, separator, tail in account_entries(text):
        password, divider, oauth = tail.partition(separator)
        if not divider or len(email) > 254:
            continue
        oauth = oauth.strip()
        candidates = set()

        client_id, divider, token_text = oauth.partition(separator)
        if divider and looks_like_client_id(client_id):
            words = token_text.split(maxsplit=1)
            token = words[0].rstrip(">\"'`),;]") if words else ""
            if looks_like_refresh_token(token):
                candidates.add((client_id.strip(), token))

        # Search for the UUID field so separators inside a refresh token survive.
        for field in CLIENT_ID_FIELD[separator].finditer(oauth):
            token = oauth[:field.start()].strip()
            if looks_like_refresh_token(token):
                candidates.add((field["client_id"], token))

        if len(candidates) == 1:
            client_id, token = candidates.pop()
            yield email, password.strip(), token, client_id


def decode_import_file(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
    if "\0" in text:
        raise ValueError("Expected a plain-text file")
    return text


def outlook_import_sources():
    sources = [request.form.get("accounts_text", "")]
    for field in ("accounts_text", "accounts_file"):
        upload = request.files.get(field)
        if upload and upload.filename:
            try:
                sources.append(decode_import_file(upload.read()))
            except (ValueError, OSError) as error:
                raise ValueError("That file could not be read as text. Paste the account text or choose a text file.") from error
    return sources


def matching_outlook_account(sources, email):
    match = None
    for source in sources:
        for record in outlook_accounts(source):
            if record[0].casefold() == email.casefold():
                match = record
    return match


def format_outlook_account(record):
    email, password, token, client_id = record
    # Prefer the export format. A separator inside a credential can require
    # one of the other accepted layouts to preserve the exact record.
    for separator in ("|", "----", ":"):
        for oauth in ((client_id, token), (token, client_id)):
            line = separator.join((email, password, *oauth))
            if list(outlook_accounts(line)) == [record]:
                return line
    raise ValueError("An Outlook account could not be formatted without changing its credentials.")


# ====================== TOKEN + EMAIL HELPERS ======================
def exchange_token(client_id: str, refresh_token: str, proxy=None, prefer_graph=False):
    client_id, refresh_token, _ = normalize_oauth_credentials(client_id, refresh_token)
    client_id = client_id.strip()
    refresh_token = refresh_token.strip()
    proxies_dict = {"http": proxy["http"], "https": proxy["https"]} if proxy else None

    # Use only the client ID supplied with this account. Refresh tokens are
    # application-bound credentials; guessing unrelated client IDs makes failures
    # harder to diagnose and can redeem a token under the wrong application.
    client_ids_to_try = [client_id] if client_id else []

    attempts = []

    def add_graph_attempts(cid):
        attempts.append({
            "url": TOKEN_URL_V2,
            "data": {
                "client_id": cid,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": "https://graph.microsoft.com/Mail.Read offline_access openid profile",
            },
            "method": "graph",
        })
        attempts.append({
            "url": TOKEN_URL_V2,
            "data": {
                "client_id": cid,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": "https://graph.microsoft.com/.default offline_access",
            },
            "method": "graph",
        })
        attempts.append({
            "url": TOKEN_URL_V1,
            "data": {
                "client_id": cid,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "resource": "https://graph.microsoft.com",
            },
            "method": "graph",
        })
        attempts.append({
            "url": TOKEN_URL_V2,
            "data": {
                "client_id": cid,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": "Mail.Read offline_access",
            },
            "method": "graph",
        })

    def add_imap_attempts(cid):
        attempts.append({
            "url": TOKEN_URL_V2,
            "data": {
                "client_id": cid,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": "https://outlook.office.com/IMAP.AccessAsUser.All offline_access",
            },
            "method": "imap",
        })
        attempts.append({
            "url": TOKEN_URL_V1,
            "data": {
                "client_id": cid,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "resource": "https://outlook.office365.com",
            },
            "method": "imap",
        })

    for cid in client_ids_to_try:
        if prefer_graph:
            add_graph_attempts(cid)
        else:
            add_imap_attempts(cid)
            add_graph_attempts(cid)

    # If prefer_graph, also try IMAP as last resort only for token validity check - no, skip IMAP for pure graph mode
    if not prefer_graph:
        for cid in client_ids_to_try:
            pass  # already added

    last_error = "All methods failed"
    for att in attempts:
        try:
            r = requests.post(att["url"], data=att["data"], timeout=REQUEST_TIMEOUT, proxies=proxies_dict)
            if r.status_code == 200:
                j = r.json()
                token = j.get("access_token")
                if token:
                    return token, j.get("refresh_token"), j.get("expires_in", 3600), att["method"], None
            else:
                if r.status_code == 429:
                    return None, None, 0, None, "Microsoft sign-in is busy (429). Try syncing later."
                try:
                    err = r.json()
                    last_error = err.get("error_description") or err.get("error") or r.text[:160]
                except Exception:
                    last_error = r.text[:160]
        except (requests.ConnectionError, requests.Timeout) as error:
            # Alternate OAuth scopes cannot fix a failed connection.
            return None, None, 0, None, str(error)[:160]
        except Exception as e:
            last_error = str(e)[:160]

    return None, None, 0, None, last_error


def graph_batch(entries, headers, proxies):
    return requests.post(
        GRAPH + "/$batch", json={"requests": entries},
        headers=headers, timeout=REQUEST_TIMEOUT, proxies=proxies,
    )


def fetch_recent_emails_graph(access_token: str, top: int = MAX_EMAILS_PER_ACCOUNT, proxy=None):
    """Return the newest messages across Inbox and Junk in one Graph batch."""
    headers = {"Authorization": f"Bearer {access_token}"}
    proxies = {"http": proxy["http"], "https": proxy["https"]} if proxy else None
    folders = {"inbox": "Inbox", "junkemail": "Junk"}

    def folder_url(folder_id):
        return (
            f"/me/mailFolders/{quote(folder_id, safe='')}/messages"
            f"?$top={top}&$select=id,subject,from,receivedDateTime,bodyPreview,isRead,hasAttachments"
            f"&$orderby=receivedDateTime%20desc"
        )

    def pull_folder(folder_id):
        response = requests.get(GRAPH + folder_url(folder_id), headers=headers, timeout=REQUEST_TIMEOUT, proxies=proxies)
        return response.status_code, response.json() if response.ok else {}

    try:
        response = graph_batch(
            [{"id": folder, "method": "GET", "url": folder_url(folder)} for folder in folders],
            headers, proxies,
        )
        if response.status_code == 200:
            replies = {
                entry["id"]: (entry["status"], entry.get("body") or {})
                for entry in response.json().get("responses", [])
                if entry.get("id") in folders and isinstance(entry.get("status"), int)
            }
        elif response.status_code in {400, 404, 405, 415, 501}:
            # Compatibility with intermediaries that reject the batch endpoint.
            replies = {}
            for folder_id in folders:
                replies[folder_id] = pull_folder(folder_id)
                if replies[folder_id][0] in {401, 429}:
                    break
        else:
            return [], f"Graph {response.status_code}"

        junk_status, _ = replies.get("junkemail", (None, {}))
        inbox_status, _ = replies.get("inbox", (None, {}))
        if junk_status == 404 and inbox_status != 429:
            # Try folder discovery only when the well-known Junk folder is missing.
            try:
                discovery = requests.get(
                    f"{GRAPH}/me/mailFolders?$top=50",
                    headers=headers, timeout=REQUEST_TIMEOUT, proxies=proxies,
                )
                if discovery.ok:
                    for folder in discovery.json().get("value", []):
                        name = (folder.get("displayName") or "").lower()
                        if "junk" in name or "spam" in name:
                            replies["junkemail"] = pull_folder(folder["id"])
                            break
            except (requests.RequestException, ValueError):
                pass  # Keep the Inbox results if Junk discovery fails.
    except requests.Timeout:
        return [], "Outlook mail server timed out. Try syncing again."
    except (requests.RequestException, ValueError):
        return [], "Could not read the Outlook mail server response."

    messages, errors = [], []
    for folder_id, label in folders.items():
        status, body = replies.get(folder_id, (None, {}))
        if status != 200:
            errors.append(f"{label}:{status}" if status is not None else f"{label}: no response")
            continue
        for message in body.get("value", []):
            sender = (message.get("from") or {}).get("emailAddress") or {}
            messages.append({
                "message_id": message.get("id"),
                "subject": message.get("subject") or "(no subject)",
                "from_name": sender.get("name") or "",
                "from_address": sender.get("address") or "",
                "received_at": (message.get("receivedDateTime") or "")[:19].replace("T", " "),
                "preview": (message.get("bodyPreview") or "").replace("\n", " ").strip()[:250],
                "is_read": int(bool(message.get("isRead"))),
                "has_attachments": int(bool(message.get("hasAttachments"))),
                "folder": label,
            })

    if not messages and errors:
        return [], " | ".join(errors)
    messages.sort(key=lambda message: message["received_at"], reverse=True)
    return messages[:top], None


def fetch_message_body_graph(access_token: str, message_id: str, proxy=None):
    """Fetch full body of one message via Microsoft Graph."""
    headers = {"Authorization": f"Bearer {access_token}"}
    url = f"{GRAPH}/me/messages/{quote(message_id, safe='')}?$select=body,subject,from,receivedDateTime,hasAttachments"
    proxies_dict = {"http": proxy["http"], "https": proxy["https"]} if proxy else None
    try:
        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT, proxies=proxies_dict)
        if r.status_code != 200:
            return None, f"Graph {r.status_code}: {r.text[:120]}"
        data = r.json()
        body = data.get("body", {})
        return {
            "subject": data.get("subject") or "(no subject)",
            "content": body.get("content") or "",
            "contentType": body.get("contentType") or "text",
            "from_name": (data.get("from") or {}).get("emailAddress", {}).get("name") or "",
            "from_address": (data.get("from") or {}).get("emailAddress", {}).get("address") or "",
            "received_at": (data.get("receivedDateTime") or "")[:19].replace("T", " "),
            "has_attachments": data.get("hasAttachments", False),
        }, None
    except Exception as e:
        return None, str(e)[:150]


def graph_body_items(subject, content, content_type):
    content = content[:750_000]
    anchors = []
    if content_type.lower() == "html":
        parser = HTMLMail()
        parser.feed(content)
        parser.close()
        parser.handle_endtag("a")
        content = "".join(parser.fragments)
        anchors = parser.anchors
    text = clean_body(content)
    codes, links = verification_items(subject, text, anchors)
    return text, codes, links


def recent_verification_items(db, account_id, messages, access_token, proxy):
    # Keep message-list requests lightweight. Fetch bodies for only the latest
    # unclassified messages, using one batch of read-only Graph requests.
    classified = {row[0] for row in db.execute(
        "SELECT message_id FROM emails WHERE account_id=? AND verification_links IS NOT NULL", (account_id,)
    )}
    pending = [message for message in messages[:MAX_EMAILS_PER_ACCOUNT] if message["message_id"] not in classified]
    if not pending:
        return {}
    requests_by_key = {str(index): message for index, message in enumerate(pending)}
    entries = [{
        "id": key,
        "method": "GET",
        "url": "/me/messages/" + quote(message["message_id"], safe="") + "?$select=body",
    } for key, message in requests_by_key.items() if message["message_id"]]
    try:
        response = graph_batch(
            entries, {"Authorization": f"Bearer {access_token}"},
            {"http": proxy["http"], "https": proxy["https"]} if proxy else None,
        )
        response.raise_for_status()
        found = {}
        for entry in response.json().get("responses", []):
            if entry.get("status") != 200 or entry.get("id") not in requests_by_key:
                continue
            message = requests_by_key[entry["id"]]
            body = entry.get("body", {}).get("body")
            if not isinstance(body, dict) or not isinstance(body.get("content"), str):
                continue
            _, codes, links = graph_body_items(message["subject"], body["content"], body.get("contentType") or "text")
            found[message["message_id"]] = (json.dumps(codes), json.dumps(links))
        return found
    except (requests.RequestException, ValueError, TypeError):
        return {}


def fetch_recent_emails_imap(email_addr: str, access_token: str, top: int = 40, proxy=None):
    """Fetch from Inbox + Junk/Spam via IMAP."""
    import imaplib
    import email as email_lib
    from email.header import decode_header

    def generate_auth_string(user, token):
        return f"user={user}\x01auth=Bearer {token}\x01\x01"

    def decode_subj(subject):
        try:
            decoded = decode_header(subject or "")
            return "".join(
                p.decode(enc or "utf-8", errors="replace") if isinstance(p, bytes) else p
                for p, enc in decoded
            )
        except Exception:
            return subject or "(no subject)"

    messages = []
    # Common folder names on Outlook.com / Hotmail
    folders_to_try = ["INBOX", "Junk Email", "Junk", "Spam"]

    try:
        mail = imaplib.IMAP4_SSL(IMAP_HOST, 993)
        mail.authenticate("XOAUTH2", lambda x: generate_auth_string(email_addr, access_token))

        # Discover actual junk folder name from server LIST
        try:
            typ, folder_list = mail.list()
            if typ == "OK" and folder_list:
                for line in folder_list:
                    s = line.decode(errors="ignore") if isinstance(line, bytes) else str(line)
                    low = s.lower()
                    if "junk" in low or "spam" in low:
                        # folder name is usually the last quoted part
                        if '"' in s:
                            fname = s.split('"')[-2]
                            if fname and fname not in folders_to_try:
                                folders_to_try.append(fname)
        except Exception:
            pass

        for folder in folders_to_try:
            try:
                # INBOX usually without quotes; others with quotes
                sel = folder if folder.upper() == "INBOX" else f'"{folder}"'
                status, _ = mail.select(sel, readonly=True)
                if status != "OK":
                    continue
                status, data = mail.search(None, "ALL")
                if status != "OK" or not data or not data[0]:
                    continue
                mail_ids = data[0].split()
                mail_ids = mail_ids[-top:] if len(mail_ids) > top else mail_ids
                mail_ids.reverse()
                folder_label = "Junk" if folder.lower() != "inbox" else "Inbox"

                for mid in mail_ids:
                    try:
                        status, msg_data = mail.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] FLAGS)")
                        if status != "OK" or not msg_data:
                            continue
                        raw = msg_data[0][1]
                        msg = email_lib.message_from_bytes(raw) if isinstance(raw, bytes) else None
                        if not msg:
                            continue
                        subject = decode_subj(msg.get("Subject", "(no subject)"))
                        from_ = msg.get("From", "")
                        from_name, from_address = "", from_
                        if "<" in from_ and ">" in from_:
                            from_name = from_.split("<")[0].strip().strip('"')
                            from_address = from_.split("<")[1].split(">")[0].strip()
                        flags = str(msg_data[0][0])
                        messages.append({
                            "message_id": f"{folder_label}-" + (mid.decode() if isinstance(mid, bytes) else str(mid)),
                            "subject": subject or "(no subject)",
                            "from_name": from_name,
                            "from_address": from_address,
                            "received_at": (msg.get("Date") or "")[:25],
                            "preview": "",
                            "is_read": 1 if "\\Seen" in flags else 0,
                            "has_attachments": 0,
                            "folder": folder_label,
                        })
                    except Exception:
                        continue
            except Exception:
                continue

        try:
            mail.logout()
        except Exception:
            pass

        messages.sort(key=lambda x: x.get("received_at") or "", reverse=True)
        return messages[:top * 2], None
    except Exception as e:
        return [], f"IMAP: {str(e)[:140]}"


def fetch_recent_emails(access_token, method, email_addr="", top=40, proxy=None):
    if method == "graph":
        return fetch_recent_emails_graph(access_token, top, proxy)
    return fetch_recent_emails_imap(email_addr, access_token, top, proxy)


# ====================== ACCOUNT PROCESSING ======================
def process_one_account(acc_row, proxies=None, max_retries=2):
    """
    Process one account using Microsoft Graph only (no IMAP).
    Used by Poll All, Auto-poll, single Check, and Graph Fetch.
    """
    with closing(connect_db()) as db:
        return poll_account_with_connection(db, acc_row, proxies, max_retries)


def cached_graph_token(account):
    token = account["access_token"]
    if not token or not account["token_expires_at"]:
        return None
    try:
        expires = datetime.fromisoformat(account["token_expires_at"])
    except (TypeError, ValueError):
        return None
    if expires.tzinfo is not None and expires > datetime.now(timezone.utc):
        return token
    return None


def graph_error_status(error, status):
    return bool(error and re.search(rf"(?:^Graph |:){status}\b", error))


def poll_account_with_connection(db, acc_row, proxies, max_retries):
    acc_id = acc_row["id"]
    version = acc_row["credential_version"]
    changed = {"status": "superseded", "error": None}
    result = {"email": acc_row["email"], "new_count": 0, "status": "ok", "error": None}

    def update(statement, values):
        row = db.execute(statement + " WHERE id=? AND credential_version=?", (*values, acc_id, version))
        db.commit()
        return bool(row.rowcount)

    proxy = get_random_proxy(proxies) if proxies else None
    tried_proxies = set()

    client_id, refresh_token, repaired = normalize_oauth_credentials(
        acc_row["client_id"], acc_row["refresh_token"]
    )
    if repaired:
        if not update(
            "UPDATE accounts SET client_id=?, refresh_token=?, status='pending', error_msg=NULL, "
            "access_token=NULL, token_expires_at=NULL",
            (client_id, refresh_token),
        ):
            return changed
    access_token = None if repaired else cached_graph_token(acc_row)

    for attempt in range(max_retries + 1):
        if proxy:
            tried_proxies.add(proxy["raw"])

        if access_token:
            messages, err = fetch_recent_emails_graph(access_token, top=MAX_EMAILS_PER_ACCOUNT, proxy=proxy)
            if graph_error_status(err, 401) and not graph_error_status(err, 429):
                db.execute(
                    "UPDATE accounts SET access_token=NULL, token_expires_at=NULL "
                    "WHERE id=? AND credential_version=? AND access_token=?",
                    (acc_id, version, access_token),
                )
                db.commit()
                access_token = None

        if not access_token:
            access_token, new_refresh, expires_in, _, err = exchange_token(
                client_id, refresh_token, proxy, prefer_graph=True
            )
            if err or not access_token:
                access_token = None
                if attempt < max_retries and proxies and "(429)" not in (err or ""):
                    available = [p for p in proxies if p["raw"] not in tried_proxies]
                    proxy = random.choice(available) if available else get_random_proxy(proxies)
                    continue
                result["status"] = "token_error"
                result["error"] = err or "No Graph token"
                saved = update(
                    "UPDATE accounts SET status=?, error_msg=?, last_check=?",
                    (result["status"], result["error"][:280], datetime.now(timezone.utc).isoformat()),
                )
                return result if saved else changed

            new_exp = (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in) - 60)).isoformat()
            refresh_token = new_refresh or refresh_token
            if not update(
                "UPDATE accounts SET access_token=?, refresh_token=?, token_expires_at=?",
                (access_token, refresh_token, new_exp),
            ):
                return changed
            messages, err = fetch_recent_emails_graph(access_token, top=MAX_EMAILS_PER_ACCOUNT, proxy=proxy)

        if err:
            throttled = graph_error_status(err, 429)
            unauthorized = graph_error_status(err, 401)
            if throttled:
                err = "Microsoft Graph is limiting requests. Try syncing later."
            elif unauthorized:
                err = (
                    "Graph 401 Unauthorized – this refresh token has no Microsoft Graph "
                    "(Mail.Read) permission. Re-auth with Graph consent or use a token that includes Graph."
                )
            if attempt < max_retries and proxies and not throttled and not unauthorized:
                available = [p for p in proxies if p["raw"] not in tried_proxies]
                proxy = random.choice(available) if available else get_random_proxy(proxies)
                continue
            result["status"] = "fetch_error"
            result["error"] = err
            saved = update(
                "UPDATE accounts SET status=?, error_msg=?, last_check=?",
                (result["status"], err[:280], datetime.now(timezone.utc).isoformat()),
            )
            return result if saved else changed

        verification = recent_verification_items(db, acc_id, messages, access_token, proxy)

        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT credential_version FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if not current or current["credential_version"] != version:
            db.rollback()
            return changed

        # Store new emails — Junk/Spam treated the same as Inbox (all is_new=1)
        new_count = 0
        for msg in messages:
            try:
                subj = msg["subject"] or "(no subject)"
                # Light tag only for visibility; does not affect sorting
                if msg.get("folder") == "Junk" and not subj.startswith("[Junk]"):
                    subj = "[Junk] " + subj
                # Normalize date to YYYY-MM-DD HH:MM:SS for consistent sorting
                recv = (msg.get("received_at") or "").strip()
                if "T" in recv:
                    recv = recv.replace("T", " ")[:19]
                elif len(recv) > 19:
                    recv = recv[:19]
                cur = db.execute(
                    """INSERT OR IGNORE INTO emails
                       (account_id, message_id, subject, from_name, from_address,
                        received_at, preview, is_read, has_attachments, is_new)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                    (acc_id, msg["message_id"], subj, msg["from_name"],
                     msg["from_address"], recv, msg["preview"],
                     msg["is_read"], msg["has_attachments"])
                )
                if cur.rowcount > 0:
                    new_count += 1
            except Exception:
                pass

        db.executemany(
            "UPDATE emails SET verification_codes=?, verification_links=? WHERE account_id=? AND message_id=?",
            [(codes, links, acc_id, message_id) for message_id, (codes, links) in verification.items()],
        )

        trim_account_cache(db, acc_id)

        db.execute(
            """UPDATE accounts SET status='ok', error_msg=NULL, last_check=?,
               last_new_count=?, total_seen = total_seen + ? WHERE id=?""",
            (datetime.now(timezone.utc).isoformat(), new_count, new_count, acc_id)
        )
        db.commit()

        result["new_count"] = new_count
        result["status"] = "ok"
        return result

    return result


# ====================== BACKGROUND SYNC ======================
def queue_sync(emails=(), mode=None):
    with sync_lock:
        pending_emails.update(emails)
        if mode:
            pending_modes.add(mode)
        sync_requested.set()


def sync_account(account_id, proxies, retries=0, skip_paused=False):
    with sync_lock:
        if account_id in active_accounts:
            if skip_paused:
                deferred_accounts.add(account_id)
            return {"status": "syncing", "error": None}
        active_accounts.add(account_id)
    row = None
    try:
        with closing(connect_db()) as db:
            row = db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not row or (skip_paused and not row["enabled"]):
            return {"status": "skipped", "error": None}
        try:
            return process_one_account(row, proxies=proxies, max_retries=retries)
        except Exception:
            with closing(connect_db()) as db, db:
                db.execute(
                    "UPDATE accounts SET status='fetch_error', error_msg=?, last_check=? "
                    "WHERE id=? AND credential_version=?",
                    ("Could not finish syncing this Outlook account.", datetime.now(timezone.utc).isoformat(),
                     account_id, row["credential_version"]),
                )
            return {"status": "fetch_error", "error": "Could not finish syncing this Outlook account."}
    finally:
        with sync_lock:
            active_accounts.discard(account_id)
            if account_id in deferred_accounts:
                deferred_accounts.discard(account_id)
                if row:
                    pending_emails.add(row["email"])
                    sync_requested.set()


def run_parallel_poll(accounts, max_workers=DEFAULT_MAX_WORKERS):
    """Keep the worker queue bounded for large saved account lists."""
    if not accounts:
        return
    proxies = load_proxies()
    workers = max(5, min(100, int(max_workers or DEFAULT_MAX_WORKERS)))
    total = len(accounts)
    poller_state.update(running=True, total=total, processed=0, progress=f"Syncing 0/{total} accounts")
    remaining = iter(accounts)
    try:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="outlook") as executor:
            pending = set()
            while not sync_stop.is_set():
                while len(pending) < workers and (account := next(remaining, None)) is not None:
                    pending.add(executor.submit(sync_account, account["id"], proxies, skip_paused=True))
                if not pending:
                    break
                done, pending = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
                poller_state["processed"] += len(done)
                poller_state["progress"] = f"Syncing {poller_state['processed']}/{total} accounts"
            for future in pending:
                future.cancel()
    finally:
        poller_state.update(running=False, progress="Auto-sync is on")


def background_poller():
    last_full = None
    while not sync_stop.is_set():
        try:
            settings = load_settings()
            interval = max(5, min(120, int(settings["poll_interval"]))) * 60
            delay = max(0, last_full + interval - time.monotonic()) if last_full is not None else 0
            sync_requested.wait(delay)
            if sync_stop.is_set():
                break

            with sync_lock:
                emails = pending_emails.copy()
                modes = pending_modes.copy()
                pending_emails.clear()
                pending_modes.clear()
                sync_requested.clear()

            settings = load_settings()
            interval = max(5, min(120, int(settings["poll_interval"]))) * 60
            full = "all" in modes or last_full is None or time.monotonic() - last_full >= interval
            if not (full or emails or modes):
                continue

            with closing(connect_db()) as db:
                accounts = db.execute(
                    "SELECT id,email,status FROM accounts WHERE enabled=1 ORDER BY id"
                ).fetchall()
            if not full:
                accounts = [
                    account for account in accounts
                    if account["email"] in emails or ("errors" in modes and "error" in (account["status"] or ""))
                ]
            run_parallel_poll(accounts, settings.get("max_workers", DEFAULT_MAX_WORKERS))
            if full:
                last_full = time.monotonic()
                if accounts:
                    poller_state["last_full_poll"] = datetime.now(timezone.utc).isoformat()
        except Exception:
            poller_state["progress"] = "Auto-sync will retry"
            sync_stop.wait(5)


# ====================== ROUTES ======================
@app.get("/home")
@app.get("/")
def home():
    if app.config.get("MAILDESK_COMBINED"):
        return render_template("home.html")
    return index()


@app.get("/outlook/")
def index():
    return render_template("index.html")


def inbox_row(row):
    codes = row["verification_codes"]
    if codes is None:
        # A Graph preview can end halfway through a signed URL.
        found_codes, _ = verification_items(row["subject"] or "", row["preview"] or "", [])
    else:
        found_codes = json.loads(codes)
    return {
        "id": row["id"], "messageId": row["message_id"], "accountId": row["account_id"],
        "accountEmail": row["email"], "subject": row["subject"] or "(No subject)",
        "sender": row["from_name"] or row["from_address"] or "Unknown sender",
        "senderEmail": row["from_address"] or "", "preview": row["preview"] or "",
        "received": row["received_at"].replace(" ", "T", 1) + "Z" if row["received_at"] else None,
        "codes": found_codes, "links": json.loads(row["verification_links"] or "[]"),
        "new": bool(row["is_new"]),
    }


@app.route("/api/dashboard")
def api_dashboard():
    db = get_db()
    term = request.args.get("q", "").strip()[:200]
    page = max(1, request.args.get("page", default=1, type=int))
    per_page = request.args.get("per_page", default=50, type=int)
    if per_page not in {50, 100, 250, 500}:
        per_page = 50
    selected = request.args.get("account", type=int)
    needle = f"%{term}%"
    count = db.execute("SELECT COUNT(*) FROM accounts WHERE email LIKE ? OR note LIKE ?", (needle, needle)).fetchone()[0]
    pages = max(1, ceil(count / per_page))
    page = min(page, pages)
    accounts = db.execute(
        """SELECT a.id, a.email, a.status, a.error_msg, a.enabled, a.last_check,
                  (SELECT COUNT(*) FROM emails e WHERE e.account_id=a.id) AS messageCount
           FROM accounts a WHERE a.email LIKE ? OR a.note LIKE ? ORDER BY a.id LIMIT ? OFFSET ?""",
        (needle, needle, per_page, (page - 1) * per_page),
    ).fetchall()
    selection = db.execute("SELECT id,email FROM accounts WHERE id=?", (selected,)).fetchone()
    if selection:
        rows = db.execute(
            """SELECT e.*, a.email FROM emails e JOIN accounts a ON a.id=e.account_id
               WHERE e.account_id=? ORDER BY e.received_at DESC, e.id DESC LIMIT ?""",
            (selected, MAX_EMAILS_PER_ACCOUNT),
        ).fetchall()
    else:
        rows = db.execute(
            """SELECT e.*, a.email FROM emails e JOIN accounts a ON a.id=e.account_id
               ORDER BY e.received_at DESC, e.id DESC LIMIT 100""",
        ).fetchall()
    stats = db.execute(
        """SELECT COUNT(*) total, COUNT(CASE WHEN status='ok' THEN 1 END) connected,
           COUNT(CASE WHEN status LIKE '%error%' THEN 1 END) errors FROM accounts"""
    ).fetchone()
    with sync_lock:
        syncing = active_accounts.copy()
    return jsonify(
        accounts=[dict(row, syncing=row["id"] in syncing) for row in accounts],
        messages=[inbox_row(row) for row in rows],
        stats=dict(stats), page=page, pages=pages, filteredTotal=count, selection=dict(selection) if selection else None,
        polling=poller_state["running"], auto=True,
        lastPoll=poller_state["last_full_poll"], progress=poller_state["progress"],
    )


@app.route("/settings", methods=["GET", "POST"])
@app.route("/outlook/settings", methods=["GET", "POST"])
def settings_page():
    settings = load_settings()
    hosted = app.config.get("MAILDESK_RAILWAY")
    proxy_text = PROXIES_FILE.read_text(encoding="utf-8") if not hosted and PROXIES_FILE.exists() else ""
    if request.method == "POST":
        try:
            max_workers = int(request.form.get("max_workers", 15))
            max_workers = max(5, min(100, max_workers))
            poll_interval = int(request.form.get("poll_interval", 30))
            poll_interval = max(5, min(120, poll_interval))
            save_settings({"max_workers": max_workers, "poll_interval": poll_interval})
            if not hosted:
                save_proxies(request.form.get("proxies_text", ""))
            queue_sync()
            if hosted:
                return jsonify(load_settings())
            flash("Settings saved.", "success")
            return redirect(url_for("settings_page"))
        except Exception as e:
            if hosted:
                return jsonify(error="Could not save Outlook settings."), 400
            flash(f"Error: {e}", "danger")
    if hosted and request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(settings)
    proxy_count = len(load_proxies())
    return render_template("settings.html", settings=settings, proxy_text=proxy_text, proxy_count=proxy_count)


@app.post("/api/import_preview")
def preview_outlook_import():
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        abort(403)
    try:
        sources = outlook_import_sources()
        if request.form.get("account_id"):
            account_id = request.form.get("account_id", type=int)
            account = get_db().execute("SELECT email FROM accounts WHERE id=?", (account_id,)).fetchone()
            if not account:
                return jsonify(error="That Outlook account is no longer in the reader."), 404
            match = matching_outlook_account(sources, account["email"])
            if match is None:
                return jsonify(error="Paste the matching account line with its updated credentials."), 400
            return jsonify(lines=format_outlook_account(match), count=1)

        records = {record[0]: record for source in sources for record in outlook_accounts(source)}
        if not records:
            return jsonify(error="No Outlook accounts with the required credential fields were found."), 400
        return jsonify(lines="\n".join(map(format_outlook_account, records.values())), count=len(records))
    except ValueError as error:
        return jsonify(error=str(error)), 400


@app.route("/import", methods=["GET", "POST"])
def import_accounts():
    if request.method == "GET":
        return redirect(url_for("index", add=1))

    in_popup = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def finish(message, count=0, status=200):
        if in_popup:
            payload = {"count": count} if status == 200 else {"error": message}
            return jsonify(payload), status
        flash(message, "success" if status == 200 else "warning")
        return redirect(url_for("index", **({"add": 1} if status != 200 else {})))

    try:
        sources = outlook_import_sources()
    except ValueError as error:
        return finish(str(error), status=400)

    db = get_db()
    saved_profile = app.config.get("MAILDESK_SAVED_PROFILE")
    target = request.form.get("account_id")
    if target:
        account_id = request.form.get("account_id", type=int)
        account = db.execute("SELECT email FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not account:
            return finish("That Outlook account is no longer in the reader.", status=404)
        matching = matching_outlook_account(sources, account["email"])
        if matching is None:
            return finish("Paste the matching account line with its updated credentials.", status=400)
        _, password, token, client_id = matching
        try:
            with db:
                updated = db.execute(
                    """UPDATE accounts SET password=?, refresh_token=?, client_id=?, status='pending',
                       access_token=NULL, token_expires_at=NULL, error_msg=NULL,
                       credential_version=credential_version+1 WHERE id=?""",
                    ("" if saved_profile else password, token, client_id, account_id),
                ).rowcount
        except sqlite3.Error:
            return finish("Outlook could not update this account.", status=500)
        if not updated:
            return finish("That Outlook account is no longer in the reader.", status=404)
        queue_sync((account["email"],))
        return finish("Account credentials updated.", count=1)

    upsert = """
        INSERT INTO accounts (email, password, refresh_token, client_id, status, error_msg)
        VALUES (?, ?, ?, ?, 'pending', NULL)
        ON CONFLICT(email) DO UPDATE SET
            password=excluded.password,
            refresh_token=excluded.refresh_token,
            client_id=excluded.client_id,
            status='pending',
            error_msg=NULL,
            access_token=NULL,
            token_expires_at=NULL,
            credential_version=accounts.credential_version+1
    """
    imported = set()
    try:
        # Process large files in batches in a single transaction.
        with db:
            batch = []
            for source in sources:
                for record in outlook_accounts(source):
                    imported.add(record[0])
                    email, password, token, client_id = record
                    batch.append((email, "" if saved_profile else password, token, client_id))
                    if len(batch) >= 1000:
                        db.executemany(upsert, batch)
                        batch.clear()
            if batch:
                db.executemany(upsert, batch)
    except sqlite3.Error:
        return finish("Outlook could not save the imported accounts.", status=500)
    if not imported:
        return finish("No Outlook accounts with the required credential fields were found.", status=400)
    queue_sync(imported)
    count = len(imported)
    return finish(f"Imported {count:,} Outlook account{'s' if count != 1 else ''}.", count=count)


@app.route("/account/<int:acc_id>")
def account_detail(acc_id):
    return redirect(url_for("index", account=acc_id))


@app.route("/force_check/<int:acc_id>", methods=["POST"])
def force_check(acc_id):
    """Single-account poll using Graph only (same as all other poll paths)."""
    db = get_db()
    acc = db.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    if acc:
        proxies = load_proxies()
        result = sync_account(acc_id, proxies, retries=2)
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.args.get("ajax"):
            return jsonify({
                "ok": result.get("status") in {"ok", "syncing", "superseded"},
                "email": acc["email"],
                "status": result.get("status"),
                "error": result.get("error"),
                "new_count": result.get("new_count", 0),
            })
        if result.get("status") in {"syncing", "superseded"}:
            flash(f"{acc['email']} is already queued or syncing.", "info")
        elif result.get("status") == "ok":
            flash(f"Graph poll OK for {acc['email']} ({result.get('new_count', 0)} new).", "success")
        else:
            flash(f"Graph poll failed for {acc['email']}: {result.get('error')}", "danger")
    else:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.args.get("ajax"):
            return jsonify({"ok": False, "error": "not found"}), 404
    return redirect(request.referrer or url_for("index"))


@app.route("/force_check_graph/<int:acc_id>", methods=["POST"])
def force_check_graph(acc_id):
    """Alias of force_check — everything uses Graph now."""
    return force_check(acc_id)


@app.route("/poll_all_now", methods=["POST"])
def poll_all_now():
    queue_sync(mode="all")
    flash("Sync queued for all enabled accounts.", "success")
    return redirect(url_for("index"))


@app.route("/full_reset", methods=["POST"])
def full_reset():
    """Clear the local Outlook data."""
    # Clear database
    db = get_db()
    db.execute("DELETE FROM emails")
    db.execute("DELETE FROM accounts")
    db.commit()

    # Clear proxies file
    try:
        if PROXIES_FILE.exists():
            PROXIES_FILE.write_text("", encoding="utf-8")
    except Exception:
        pass

    # Reset settings to defaults
    save_settings({"max_workers": DEFAULT_MAX_WORKERS, "poll_interval": POLL_INTERVAL_MINUTES})

    queue_sync()
    flash("Local Outlook data cleared.", "warning")
    return redirect(url_for("settings_page"))




@app.route("/bulk_delete", methods=["POST"])
def bulk_delete():
    """Delete selected accounts completely (and their stored emails)."""
    ids = request.form.getlist("account_ids")
    if not ids:
        flash("No accounts selected.", "warning")
        return redirect(url_for("index"))
    db = get_db()
    deleted = 0
    for raw in ids:
        try:
            acc_id = int(raw)
        except ValueError:
            continue
        db.execute("DELETE FROM emails WHERE account_id = ?", (acc_id,))
        cur = db.execute("DELETE FROM accounts WHERE id = ?", (acc_id,))
        deleted += cur.rowcount
    db.commit()
    flash(f"Removed {deleted} account(s).", "info")
    return redirect(url_for("index"))


@app.route("/bulk_note", methods=["POST"])
def bulk_note():
    """Set or clear a note/tag on selected accounts."""
    ids = request.form.getlist("account_ids")
    note = (request.form.get("note") or "").strip()[:200]
    if not ids:
        flash("No accounts selected.", "warning")
        return redirect(url_for("index"))
    db = get_db()
    updated = 0
    for raw in ids:
        try:
            acc_id = int(raw)
        except ValueError:
            continue
        cur = db.execute("UPDATE accounts SET note = ? WHERE id = ?", (note, acc_id))
        updated += cur.rowcount
    db.commit()
    if note:
        flash(f"Note set on {updated} account(s).", "success")
    else:
        flash(f"Note cleared on {updated} account(s).", "success")
    return redirect(url_for("index"))


@app.route("/set_note/<int:acc_id>", methods=["POST"])
def set_note(acc_id):
    note = (request.form.get("note") or "").strip()[:200]
    db = get_db()
    db.execute("UPDATE accounts SET note = ? WHERE id = ?", (note, acc_id))
    db.commit()
    flash("Note saved.", "success")
    return redirect(url_for("index"))

@app.route("/toggle/<int:acc_id>", methods=["POST"])
def toggle_account(acc_id):
    db = get_db()
    db.execute("UPDATE accounts SET enabled = 1 - enabled WHERE id = ?", (acc_id,))
    db.commit()
    return redirect(url_for("index"))


@app.route("/delete/<int:acc_id>", methods=["POST"])
def delete_account(acc_id):
    db = get_db()
    removed = db.execute("DELETE FROM accounts WHERE id=?", (acc_id,)).rowcount
    db.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        if not removed:
            return jsonify(error="That Outlook account is no longer in the reader."), 404
        return jsonify(ok=True)
    flash("Account removed.", "info")
    return redirect(url_for("index"))


@app.route("/api/remove_accounts", methods=["POST"])
def remove_accounts():
    payload = request.get_json(silent=True)
    ids = payload.get("accountIds") if isinstance(payload, dict) else None
    if not isinstance(ids, list) or not ids or any(
        type(account_id) is not int or not 0 < account_id <= 2**63 - 1 for account_id in ids
    ):
        return jsonify(error="Choose at least one account to remove."), 400
    db = get_db()
    with db:
        removed = db.executemany("DELETE FROM accounts WHERE id=?", [(account_id,) for account_id in set(ids)]).rowcount
    return jsonify(removed=removed)


@app.route("/mark_all_seen", methods=["POST"])
def mark_all_seen():
    db = get_db()
    db.execute("UPDATE emails SET is_new = 0")
    db.commit()
    flash("All marked as seen.", "success")
    return redirect(url_for("index"))


@app.route("/api/stats")
def api_stats():
    """Live stats for auto-refresh of the summary cards."""
    db = get_db()
    stats = db.execute("""
        SELECT COUNT(*) as total,
               SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) as healthy,
               SUM(CASE WHEN status LIKE '%error%' THEN 1 ELSE 0 END) as errors,
               SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) as enabled
        FROM accounts
    """).fetchone()
    return jsonify({
        "total": stats["total"] or 0,
        "healthy": stats["healthy"] or 0,
        "errors": stats["errors"] or 0,
        "enabled": stats["enabled"] or 0,
    })


@app.route("/api/account_emails/<int:acc_id>")
def api_account_emails(acc_id):
    """Return emails of one account for the dynamic right panel."""
    db = get_db()
    acc = db.execute("SELECT email, status FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    if not acc:
        return jsonify({"error": "not found"}), 404
    emails = db.execute(
        """SELECT message_id, subject, from_name, from_address, received_at, preview, is_new
           FROM emails WHERE account_id = ? ORDER BY received_at DESC, id DESC LIMIT ?""",
        (acc_id, MAX_EMAILS_PER_ACCOUNT),
    ).fetchall()
    return jsonify({
        "email": acc["email"],
        "status": acc["status"],
        "emails": [dict(e) for e in emails]
    })


@app.route("/api/message_body/<int:acc_id>/<path:message_id>")
def api_message_body(acc_id, message_id):
    """Fetch full body of a specific message (on demand)."""
    db = get_db()
    acc = db.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    if not acc:
        return jsonify({"error": "Account not found"}), 404

    # Graph-scoped token only
    proxies = load_proxies()
    proxy = get_random_proxy(proxies) if proxies else None
    client_id, refresh_token, repaired = normalize_oauth_credentials(
        acc["client_id"], acc["refresh_token"]
    )
    if repaired:
        db.execute(
            "UPDATE accounts SET client_id=?, refresh_token=? WHERE id=? AND credential_version=?",
            (client_id, refresh_token, acc_id, acc["credential_version"])
        )
        db.commit()

    access_token, new_refresh, expires_in, method, err = exchange_token(
        client_id, refresh_token, proxy, prefer_graph=True
    )
    if err or not access_token:
        return jsonify({"error": f"Graph token error: {err}"}), 400

    if new_refresh:
        new_exp = (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in) - 60)).isoformat()
        db.execute(
            "UPDATE accounts SET access_token=?, refresh_token=?, token_expires_at=? "
            "WHERE id=? AND credential_version=? AND refresh_token=?",
            (access_token, new_refresh, new_exp, acc_id, acc["credential_version"], refresh_token)
        )
        db.commit()

    # Always try Graph body first
    body_data, err = fetch_message_body_graph(access_token, message_id, proxy)
    if not err and body_data:
        text, codes, links = graph_body_items(body_data["subject"], body_data["content"], body_data["contentType"])
        db.execute(
            "UPDATE emails SET verification_codes=?, verification_links=? WHERE account_id=? AND message_id=?",
            (json.dumps(codes), json.dumps(links), acc_id, message_id),
        )
        db.commit()
        return jsonify({**body_data, "content": text, "contentType": "text", "codes": codes, "links": links})

    # Fallback: local preview
    row = db.execute(
        "SELECT subject, from_name, from_address, received_at, preview FROM emails WHERE account_id=? AND message_id=?",
        (acc_id, message_id)
    ).fetchone()
    if not row:
        return jsonify({
            "error": (err or "Full body unavailable") +
            " — Token may lack Graph Mail.Read. Re-auth with Graph consent."
        }), 400
    return jsonify({
        "subject": row["subject"],
        "content": row["preview"] or "(Preview only – full body needs a working Graph token.)",
        "contentType": "text",
        "from_name": row["from_name"],
        "from_address": row["from_address"],
        "received_at": row["received_at"],
        "has_attachments": False,
    })


@app.route("/poll_errors_now", methods=["POST"])
def poll_errors_now():
    queue_sync(mode="errors")
    flash("Sync queued for accounts with errors.", "success")
    return redirect(url_for("index"))


@app.route("/export_email_pass", methods=["GET", "POST"])
def export_email_pass():
    """Export email and password from the reader or a provided Outlook import list."""
    from_import = request.method == "POST"
    pipe_format = from_import or request.args.get("format") == "pipe"
    if from_import:
        if request.headers.get("X-Requested-With") != "XMLHttpRequest":
            abort(403)
        try:
            accounts = {email: password for source in outlook_import_sources()
                        for email, password, _, _ in outlook_accounts(source)}
        except ValueError as error:
            return jsonify(error=str(error)), 400
    else:
        rows = get_db().execute("SELECT email, password FROM accounts ORDER BY id ASC")
        accounts = dict(rows)

    delimiter = "|" if pipe_format else ":"
    lines = [f"{email}{delimiter}{password or ''}" for email, password in accounts.items()
             if password or not pipe_format]
    if pipe_format and not lines:
        message = ("No Outlook entries with passwords were found in the import list." if from_import else
                   "This reader has no saved Outlook passwords. Export from the original import list instead.")
        return jsonify(error=message), 400
    return Response(
        "\n".join(lines),
        mimetype="text/plain",
        headers={"Content-Disposition": "attachment; filename=accounts_email_pass.txt"},
    )


@app.route("/export_original_format/<field_order>")
def export_original_format(field_order):
    """Download all current accounts in one of the supported four-field import formats."""
    formats = {
        # Keep the original route keys for backward compatibility with the
        # previous build's dashboard links.
        "client_refresh": {
            "fields": ("email", "password", "client_id", "refresh_token"),
            "delimiter": "|",
            "filename": "accounts_pipe_client_refresh.txt",
        },
        "refresh_client": {
            "fields": ("email", "password", "refresh_token", "client_id"),
            "delimiter": "|",
            "filename": "accounts_pipe_refresh_client.txt",
        },
        "dash_client_refresh": {
            "fields": ("email", "password", "client_id", "refresh_token"),
            "delimiter": "----",
            "filename": "accounts_dash_client_refresh.txt",
        },
        "dash_refresh_client": {
            "fields": ("email", "password", "refresh_token", "client_id"),
            "delimiter": "----",
            "filename": "accounts_dash_refresh_client.txt",
        },
        "colon_client_refresh": {
            "fields": ("email", "password", "client_id", "refresh_token"),
            "delimiter": ":",
            "filename": "accounts_colon_client_refresh.txt",
        },
        "colon_refresh_client": {
            "fields": ("email", "password", "refresh_token", "client_id"),
            "delimiter": ":",
            "filename": "accounts_colon_refresh_client.txt",
        },
    }

    selected = formats.get(field_order)
    if selected is None:
        return "Unsupported export format", 400

    db = get_db()
    rows = db.execute(
        "SELECT email, password, client_id, refresh_token FROM accounts ORDER BY id ASC"
    ).fetchall()

    lines = []
    for row in rows:
        values = [(row[field] or "") for field in selected["fields"]]
        lines.append(selected["delimiter"].join(values))

    content = "\n".join(lines)
    from flask import Response
    return Response(
        content,
        mimetype="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{selected["filename"]}"'
        },
    )


@app.route("/api/status")
def api_status():
    return jsonify(poller_state)


# ====================== MAIN ======================
@contextmanager
def reader_server():
    with make_server(HOST, PORT, app, threaded=True) as server:
        init_db()
        sync_stop.clear()
        threading.Thread(target=background_poller, daemon=True, name="outlook-auto-sync").start()
        try:
            yield server
        finally:
            sync_stop.set()
            sync_requested.set()


def main():
    try:
        with reader_server() as server:
            url = f"http://{HOST}:{PORT}"
            print(f"Maildesk Outlook is running at {url}. Press Ctrl+C to stop.", flush=True)
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
