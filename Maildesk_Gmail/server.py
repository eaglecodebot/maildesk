"""A single-user, loopback-only web server for Maildesk."""

import argparse
import json
import re
import threading
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path

from flask import Blueprint, Flask, Response, abort, current_app, jsonify, render_template, request, send_from_directory
from werkzeug.exceptions import BadRequest
from werkzeug.serving import make_server

if __package__:
    from .account_store import AccountStore, StoreError
    from .mail_reader import MailError, RECENT_MESSAGES, read_inbox
    from .account_text import CLIENT_ID_PATTERN, account_entries
else:
    from account_store import AccountStore, StoreError
    from mail_reader import MailError, RECENT_MESSAGES, read_inbox
    from account_text import CLIENT_ID_PATTERN, account_entries


ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
DATABASE = ROOT / "monitor.db"
HOST = "127.0.0.1"
PORT = 8781
MAX_IMPORT_BYTES = 1024 * 1024
MAX_REQUEST = 2 * MAX_IMPORT_BYTES + 8192
ASSETS = {"app.js", "account_import.js", "account_removal.js", "gmail.svg", "settings.js", "styles.css"}
gmail = Blueprint("gmail", __name__, template_folder="web")
APP_PASSWORD = re.compile(r"[a-z0-9]{16}", re.I)
PASSWORD_FIELD = re.compile(
    r"(?P<password>[a-z0-9]{16}|(?:[a-z0-9]{4}[ \t\u00a0]+){3}[a-z0-9]{4})"
    r"(?=$|[\s.,;:|>\"'`\])}]|----)",
    re.I | re.ASCII,
)
OAUTH_ID = re.compile(rf"\b{CLIENT_ID_PATTERN}\b", re.I)


def now():
    return datetime.now(timezone.utc).isoformat()


class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def parse_accounts(raw):
    if not isinstance(raw, str) or len(raw.encode("utf-8", errors="replace")) > MAX_IMPORT_BYTES:
        raise APIError(400, "Paste account text or choose a text file up to 1 MB.")
    accounts = {}
    for address, separator, tail in account_entries(raw):
        match = PASSWORD_FIELD.match(tail)
        remaining = tail[match.end():].lstrip() if match else ""
        if remaining.startswith(separator) and OAUTH_ID.search(remaining):
            continue
        password = "".join((match["password"] if match else tail).split())
        if len(address) <= 254 and APP_PASSWORD.fullmatch(password):
            accounts[address.lower()] = password
    if not accounts:
        raise APIError(400, "No Gmail accounts found. Each entry needs a Gmail address and a 16-character App Password.")
    return accounts


def format_accounts(accounts):
    return "\n".join(f"{email}|{password}" for email, password in accounts)


class Maildesk:
    def __init__(self, database_path, store=None):
        self.store = AccountStore(database_path) if store is None else store
        self.lock = threading.RLock()
        self.accounts, inboxes, self.sync_minutes = self.store.load()
        self.runtime = {account_id: self.new_runtime() | inbox for account_id, inbox in inboxes.items()}
        self.revision = 0
        self.last_sync = max((inbox["lastSync"] for inbox in inboxes.values() if inbox["lastSync"]), default=None)
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="gmail")
        self.stop = threading.Event()
        self.schedule_changed = threading.Event()

        self.sync(automatic=True)

    def settings(self):
        with self.lock:
            return {"syncMinutes": self.sync_minutes}

    def update_settings(self, sync_minutes):
        if type(sync_minutes) is not int or not 1 <= sync_minutes <= 120:
            raise APIError(400, "Choose a sync interval from 1 to 120 minutes.")
        with self.lock:
            try:
                self.store.save_settings(sync_minutes)
            except StoreError as error:
                raise APIError(500, str(error)) from error
            self.sync_minutes = sync_minutes
            self.revision += 1
            self.schedule_changed.set()
            return self.settings()

    def export_accounts(self):
        with self.lock:
            return format_accounts((record["email"], record["password"]) for record in self.accounts.values())

    @staticmethod
    def new_runtime():
        return {"status": "ready", "error": "", "errorType": "", "lastSync": None,
                "uidvalidity": None, "messages": {}}

    def import_accounts(self, raw):
        incoming = parse_accounts(raw)
        with self.lock:
            by_address = {record["email"]: account_id for account_id, record in self.accounts.items()}
            credentials = {}
            for address, password in incoming.items():
                account_id = by_address.get(address) or uuid.uuid4().hex
                credentials[account_id] = {"email": address, "password": password}
            try:
                self.store.save_accounts(credentials)
            except StoreError as error:
                raise APIError(500, str(error)) from error
            self.accounts.update(credentials)
            for account_id in credentials:
                previous = self.runtime.get(account_id)
                runtime = self.new_runtime()
                if previous:
                    runtime["messages"] = previous["messages"]
                    runtime["uidvalidity"] = previous["uidvalidity"]
                    runtime["lastSync"] = previous["lastSync"]
                self.runtime[account_id] = runtime
            self.revision += 1
            self.sync(credentials)
            return {"count": len(incoming)}

    def remove(self, account_id):
        with self.lock:
            if not self.remove_accounts([account_id]):
                raise APIError(404, "That account is no longer in the reader.")

    def remove_accounts(self, account_ids):
        with self.lock:
            removed = self.accounts.keys() & set(account_ids)
            if not removed:
                return 0
            try:
                self.store.remove_accounts(removed)
            except StoreError as error:
                raise APIError(500, str(error)) from error
            for account_id in removed:
                del self.accounts[account_id]
                del self.runtime[account_id]
            self.last_sync = max((item["lastSync"] for item in self.runtime.values() if item["lastSync"]), default=None)
            self.revision += 1
            return len(removed)

    def sync(self, ids=None, automatic=False):
        with self.lock:
            started = 0
            for account_id in (self.accounts if ids is None else ids):
                record = self.runtime.get(account_id)
                if record is None:
                    raise APIError(404, "That account is no longer in the reader.")
                if record["status"] == "syncing" or (automatic and record["errorType"] in {"auth", "mailbox"}):
                    continue
                record["status"] = "syncing"
                record["error"] = ""
                self.executor.submit(self.sync_account, account_id, record)
                started += 1
            if started:
                self.revision += 1
            return started

    def sync_account(self, account_id, record):
        with self.lock:
            if self.runtime.get(account_id) is not record:
                return
            credential = self.accounts[account_id]
            cached = record["messages"]
            uidvalidity = record["uidvalidity"]
        try:
            new_uidvalidity, messages = read_inbox(credential["email"], credential["password"], cached, uidvalidity)
            if len(messages) > RECENT_MESSAGES:
                messages = {uid: messages[uid] for uid in sorted(messages, key=int, reverse=True)[:RECENT_MESSAGES]}
        except MailError as error:
            changes = {"status": "error", "error": str(error), "errorType": error.kind}
        except Exception:
            changes = {"status": "error", "error": "This inbox could not be read. Try syncing again.", "errorType": "network"}
        else:
            changes = {
                "status": "ok", "error": "", "errorType": "", "lastSync": now(),
                "uidvalidity": new_uidvalidity, "messages": messages,
            }
        with self.lock:
            if self.runtime.get(account_id) is not record:
                return
            if changes["status"] == "ok":
                try:
                    self.store.save_inbox(
                        account_id, new_uidvalidity, changes["lastSync"],
                        messages if messages != cached else None,
                    )
                except StoreError as error:
                    changes = {"status": "error", "error": str(error), "errorType": "storage"}
                else:
                    self.last_sync = changes["lastSync"]
            record.update(changes)
            self.revision += 1

    def auto_sync(self):
        while not self.stop.is_set():
            if self.schedule_changed.wait(self.sync_minutes * 60):
                self.schedule_changed.clear()
            elif not self.stop.is_set():
                self.sync(automatic=True)

    def snapshot(self):
        with self.lock:
            accounts = []
            messages = []
            for account_id, account in self.accounts.items():
                record = self.runtime[account_id]
                accounts.append({
                    "id": account_id, "email": account["email"], "messageCount": len(record["messages"]),
                    "status": record["status"], "error": record["error"], "lastSync": record["lastSync"],
                })
                for uid in sorted(record["messages"], key=int, reverse=True):
                    message = record["messages"][uid]
                    summary = {key: value for key, value in message.items() if key != "body"}
                    summary.update({"accountId": account_id, "id": f"{account_id}.{uid}"})
                    messages.append(summary)
            messages.sort(key=lambda message: datetime.fromisoformat(message["received"]).timestamp(), reverse=True)
            return {
                "accounts": accounts, "messages": messages,
                "revision": self.revision, "lastSync": self.last_sync, "syncSeconds": self.sync_minutes * 60,
            }

    def message(self, message_id):
        with self.lock:
            account_id, _, uid = message_id.partition(".")
            message = self.runtime.get(account_id, {}).get("messages", {}).get(uid)
            if not message:
                raise APIError(404, "This message is outside the current inbox window.")
            return message


@gmail.errorhandler(APIError)
def api_error(error):
    return jsonify(error=str(error)), error.status


@gmail.after_request
def local_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    return response


@gmail.get("/")
def index():
    return render_template("gmail_index.html")


@gmail.get("/settings")
def settings_page():
    return render_template("gmail_settings.html")


@gmail.get("/<filename>")
def asset(filename):
    if filename not in ASSETS:
        abort(404)
    return send_from_directory(WEB, filename)


def read_json():
    if request.mimetype != "application/json":
        raise APIError(415, "Send the account data as JSON.")
    if not 0 < (request.content_length or 0) <= MAX_REQUEST:
        raise APIError(413, "The request is too large or empty.")
    try:
        data = request.get_json()
    except BadRequest as error:
        raise APIError(400, "The request data could not be read.") from error
    if not isinstance(data, dict):
        raise APIError(400, "The request data could not be read.")
    return data


@gmail.route("/api/<path:action>", methods=["GET", "POST"])
def api(action):
    if request.headers.get("X-Maildesk") != "1":
        raise APIError(403, "Open the reader directly to use this action.")
    reader = current_app.extensions["maildesk_gmail"]
    if request.method in {"GET", "HEAD"}:
        if action == "state":
            return jsonify(reader.snapshot())
        if action == "settings":
            return jsonify(reader.settings())
        if action == "export":
            return Response(
                reader.export_accounts(),
                mimetype="text/plain",
                headers={"Content-Disposition": 'attachment; filename="gmail_accounts.txt"'},
            )
        if action.startswith("message/"):
            return jsonify(reader.message(action.removeprefix("message/")))
        raise APIError(404, HTTPStatus.NOT_FOUND.phrase)

    data = read_json()
    if action == "import_preview":
        accounts = parse_accounts(data.get("lines"))
        return jsonify(lines=format_accounts(accounts.items()), count=len(accounts))
    if action == "import":
        return jsonify(reader.import_accounts(data.get("lines")))
    if action == "settings":
        return jsonify(reader.update_settings(data.get("syncMinutes")))
    if action == "sync":
        account_id = data.get("accountId")
        if account_id is not None and not isinstance(account_id, str):
            raise APIError(400, "Choose a valid account.")
        return jsonify(started=reader.sync([account_id] if account_id else None))
    if action == "remove":
        account_id = data.get("accountId")
        if not isinstance(account_id, str):
            raise APIError(400, "Choose an account to remove.")
        reader.remove(account_id)
        return jsonify({})
    if action == "remove_accounts":
        account_ids = data.get("accountIds")
        if not isinstance(account_ids, list) or not account_ids or any(
            not isinstance(account_id, str) or not account_id for account_id in account_ids
        ):
            raise APIError(400, "Choose at least one account to remove.")
        return jsonify(removed=reader.remove_accounts(account_ids))
    raise APIError(404, HTTPStatus.NOT_FOUND.phrase)


@contextmanager
def running_reader(app, database_path=None, store=None):
    reader = Maildesk(DATABASE if database_path is None else database_path, store=store)
    app.extensions["maildesk_gmail"] = reader
    scheduler = threading.Thread(target=reader.auto_sync, daemon=True, name="gmail-auto-sync")
    scheduler.start()
    try:
        yield
    finally:
        reader.stop.set()
        reader.schedule_changed.set()
        scheduler.join()
        reader.executor.shutdown(wait=True, cancel_futures=True)


def main():
    parser = argparse.ArgumentParser(description="Run the standalone Gmail reader.")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--open", action="store_true", help="Open the reader in the default browser.")
    args = parser.parse_args()

    app = Flask(__name__)
    app.register_blueprint(gmail)

    @app.before_request
    def require_loopback_request():
        port = server.server_address[1]
        origin = request.headers.get("Origin")
        if (
            request.host not in {f"{HOST}:{port}", f"localhost:{port}"}
            or request.headers.get("Sec-Fetch-Site") in {"same-site", "cross-site"}
            or (origin and origin != request.host_url.rstrip("/"))
        ):
            abort(403)

    try:
        with make_server(HOST, args.port, app, threaded=True) as server, running_reader(app):
            url = f"http://{HOST}:{server.server_address[1]}"
            print(f"Maildesk Gmail is running at {url}. Press Ctrl+C to stop.", flush=True)
            if args.open:
                threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except StoreError as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
