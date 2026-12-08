"""Account persistence and authentication for the Railway deployment."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from Maildesk_Gmail.account_store import StoreError


SIGN_IN = "/sign-in"
SIGN_OUT = "/_session/sign-out"
USER_COOKIE = "__Host-maildesk-user"
ADMIN_COOKIE = "__Host-maildesk-admin"
USER_LIFETIME = timedelta(days=365)
ADMIN_LIFETIME = timedelta(hours=8)
MIN_SECRET_LENGTH = 15
MIN_ADMIN_PASSWORD_LENGTH = 6
SHORT_CODE_LENGTH = 6
CODE_PATTERN = re.compile(rf"[a-zA-Z0-9._~-]{{{SHORT_CODE_LENGTH},128}}")
COMMON_SHORT_SECRETS = {
    "123456", "1234567", "12345678", "123456789", "1234567890", "654321",
    "abc123", "admin123", "admin1234", "pass123", "password", "password1", "qwerty", "qwerty1", "qwerty123", "secret123",
}
TOKEN_PATTERN = re.compile(r"[a-zA-Z0-9_-]{43}")


class ProfileConfigurationError(ValueError):
    """A Railway variable needs to be added or corrected before startup."""


class StorageError(Exception):
    """A saved profile could not be read or updated."""


class ProfileChanged(StorageError):
    """Another deployment has a newer copy of the saved profile."""


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def set_cookie(response, name, token, lifetime):
    # Users can reopen a bookmarked or shared reader link in their usual browser.
    same_site = "Lax" if name == USER_COOKIE else "Strict"
    response.set_cookie(name, token, max_age=int(lifetime.total_seconds()), path="/",
                        secure=True, httponly=True, samesite=same_site)


def clear_cookie(response, name):
    same_site = "Lax" if name == USER_COOKIE else "Strict"
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite=same_site)


def request_origin_allowed(request, *, require_origin=False):
    site = request.headers.get("Sec-Fetch-Site")
    origin = request.headers.get("Origin")
    if site in {"cross-site", "same-site"}:
        return False
    if origin == request.host_url.rstrip("/"):
        return True
    if origin in {None, "null"} and site == "same-origin":
        return True
    return origin is None and not require_origin


def admin_url(value):
    url = urlsplit(value)
    path = url.path.rstrip("/")
    forbidden = {"gmail", "outlook", "api", "static", "home", "settings", "sign-in", "import", "account",
                 "force_check", "force_check_graph", "poll_all_now", "full_reset", "bulk_delete", "bulk_note",
                 "set_note", "toggle", "delete", "mark_all_seen", "poll_errors_now", "export_email_pass",
                 "export_original_format", "_tab", "_session"}
    if (url.query or url.fragment or url.username or url.password or
            (url.netloc and (url.scheme != "https" or not url.hostname)) or
            (url.scheme and not url.netloc) or
            not re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", path) or
            path.split("/")[1] in forbidden):
        raise ProfileConfigurationError("MAILDESK_ADMIN_PATH must be an unused URL path, such as /team-admin.")
    return path


class ProfileRepository:
    def __init__(self, database, key, path, admin_password, admin_username="admin"):
        self.profiles = database["profiles"]
        self.sessions = database["sessions"]
        self.attempts = database["login_attempts"]
        try:
            self.cipher = Fernet(key)
        except ValueError as error:
            raise ProfileConfigurationError("MAILDESK_DATA_KEY is invalid. Generate it using the command in RAILWAY.md.") from error
        self.auth_key = hmac.digest(base64.urlsafe_b64decode(key), b"maildesk-auth-v1", "sha256")
        self.admin_path = admin_url(path)
        username = admin_username.strip()
        if not 1 <= len(username) <= 128:
            raise ProfileConfigurationError("MAILDESK_ADMIN_USERNAME must be between 1 and 128 characters.")
        if not MIN_ADMIN_PASSWORD_LENGTH <= len(admin_password) <= 256 or not admin_password.strip():
            raise ProfileConfigurationError(
                f"MAILDESK_ADMIN_PASSWORD must be between {MIN_ADMIN_PASSWORD_LENGTH} and 256 characters.")
        self.short_admin_password = len(admin_password) < MIN_SECRET_LENGTH
        password_normalized = admin_password.strip().casefold()
        is_common_password = password_normalized in COMMON_SHORT_SECRETS or len(set(password_normalized)) == 1
        if self.short_admin_password and is_common_password:
            raise ProfileConfigurationError(
                "MAILDESK_ADMIN_PASSWORD is a common or repeated-character password. Choose a different value.")
        self.admin_username_hash = self.signature("admin-name\0" + username)
        self.admin_password_hash = self.signature("admin-password\0" + admin_password)
        self.admin_revision = self.signature(f"admin\0{self.admin_path}\0{self.admin_username_hash}\0{self.admin_password_hash}")
        self.profiles.create_index("code_hash", unique=True)
        self.sessions.create_index("expires_at", expireAfterSeconds=0)
        self.attempts.create_index("expires_at", expireAfterSeconds=0)

    @classmethod
    def from_environment(cls):
        names = ("MONGODB_URI", "MAILDESK_DATA_KEY", "MAILDESK_ADMIN_PATH", "MAILDESK_ADMIN_PASSWORD")
        values = {name: os.environ.get(name) for name in names}
        if not any(values.values()):
            return None
        missing = [name for name, value in values.items() if not value]
        if missing:
            message = "Add the missing Maildesk variables on your Railway service and deploy: " + ", ".join(missing) + "."
            if "MAILDESK_DATA_KEY" in missing:
                message += " Use the key generation command in RAILWAY.md."
            raise ProfileConfigurationError(message)
        from pymongo import MongoClient

        client = MongoClient(values["MONGODB_URI"], tz_aware=True, tls=True,
                             serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, timeoutMS=8000)
        try:
            repository = cls(client[os.environ.get("MAILDESK_MONGO_DB", "maildesk")],
                             values["MAILDESK_DATA_KEY"], values["MAILDESK_ADMIN_PATH"],
                             values["MAILDESK_ADMIN_PASSWORD"], os.environ.get("MAILDESK_ADMIN_USERNAME", "admin"))
        except Exception:
            client.close()
            raise
        return repository

    def signature(self, value):
        return hmac.new(self.auth_key, value.encode("utf-8"), "sha256").hexdigest()

    def authenticate_admin(self, username, password):
        username_ok = hmac.compare_digest(self.signature("admin-name\0" + username.strip()), self.admin_username_hash)
        password_ok = hmac.compare_digest(self.signature("admin-password\0" + password), self.admin_password_hash)
        return username_ok and password_ok

    def code_hash(self, code):
        return self.signature("code\0" + code)

    def reserve_attempt(self, scope, address, *, window_seconds=60, limit=10):
        from pymongo import ReturnDocument
        from pymongo.errors import DuplicateKeyError

        stamp = now()
        window = int(stamp.timestamp()) // window_seconds
        key = self.signature(f"attempt\0{scope}\0{address}\0{window}")
        query = {"_id": key}
        update = {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": stamp + timedelta(seconds=2 * window_seconds)}}
        try:
            entry = self.attempts.find_one_and_update(query, update, upsert=True,
                                                      return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            entry = self.attempts.find_one_and_update(query, update, return_document=ReturnDocument.AFTER)
        return key if entry["count"] <= limit else None

    def release_attempt(self, key):
        self.attempts.update_one({"_id": key, "count": {"$gt": 0}}, {"$inc": {"count": -1}})

    def save_profile_code(self, session_id, code, *, ident=None, label=None):
        creating = ident is None
        ident = ident or secrets.token_hex(16)
        receipt_id = secrets.token_hex(16)
        result = f"{ident}.{receipt_id}"
        # Save the encrypted confirmation and the code hash in one document write.
        receipt = {
            "id": receipt_id, "session_id": session_id, "expires_at": now() + timedelta(minutes=5),
            "value": self.encrypt_account(session_id, "admin-result", result, {"code": code, "created": creating}),
        }
        fields = {"code_hash": self.code_hash(code), "admin_receipt": receipt}
        if creating:
            self.profiles.insert_one({
                "_id": ident, "label": label, "revision": 0, "enabled": True,
                "gmail_revision": 0, "outlook_revision": 0, **fields,
            })
        elif not self.profiles.update_one({"_id": ident}, {"$set": fields, "$inc": {"revision": 1}}).matched_count:
            return None
        return result

    def take_profile_code_receipt(self, session_id, result):
        ident, _, receipt_id = result.partition(".")
        if not re.fullmatch(r"[a-f0-9]{32}\.[a-f0-9]{32}", result):
            return None
        profile = self.profiles.find_one_and_update(
            {"_id": ident, "admin_receipt.id": receipt_id, "admin_receipt.session_id": session_id},
            {"$unset": {"admin_receipt": ""}}, projection={"admin_receipt": 1},
        )
        if not profile or profile["admin_receipt"]["expires_at"] <= now():
            return None
        return self.decrypt_account(session_id, "admin-result", result, profile["admin_receipt"]["value"])

    def set_profile_enabled(self, ident, enabled):
        return self.profiles.update_one(
            {"_id": ident}, {"$set": {"enabled": enabled}, "$inc": {"revision": 1}},
        ).matched_count

    def delete_profile(self, ident):
        self.profiles.delete_one({"_id": ident})

    def revoke_profile_sessions(self, ident):
        self.sessions.delete_many({"scope": "user", "owner": ident})

    def authenticate(self, code):
        if not CODE_PATTERN.fullmatch(code):
            return None
        return self.profiles.find_one({"code_hash": self.code_hash(code), "enabled": True},
                                      {"_id": 1, "revision": 1})

    def issue_session(self, scope, owner, revision):
        token = secrets.token_urlsafe(32)
        session_id = digest(token)
        lifetime = USER_LIFETIME if scope == "user" else ADMIN_LIFETIME
        self.sessions.insert_one({"_id": session_id, "scope": scope, "owner": owner,
                                  "revision": revision, "expires_at": now() + lifetime})
        if scope == "user" and not self.profiles.find_one(
            {"_id": owner, "revision": revision, "enabled": True}, {"_id": 1},
        ):
            self.sessions.delete_one({"_id": session_id})
            return None
        return token

    def get_session(self, request, scope):
        name = USER_COOKIE if scope == "user" else ADMIN_COOKIE
        token = request.cookies.get(name, "")
        if not TOKEN_PATTERN.fullmatch(token):
            return None
        session = self.sessions.find_one({"_id": digest(token), "scope": scope, "expires_at": {"$gt": now()}})
        if not session:
            return None
        if scope == "admin":
            return session if hmac.compare_digest(session["revision"], self.admin_revision) else None
        profile = self.profiles.find_one({"_id": session["owner"], "revision": session["revision"], "enabled": True},
                                         {"_id": 1})
        return session if profile else None

    def renew_user(self, session):
        if session["expires_at"] < now() + USER_LIFETIME - timedelta(days=1):
            return self.sessions.update_one({"_id": session["_id"]},
                                            {"$max": {"expires_at": now() + USER_LIFETIME}}).matched_count
        return False

    def sign_out(self, session):
        self.sessions.delete_one({"_id": session["_id"]})

    def encrypt_account(self, owner, provider, ident, fields):
        return self.cipher.encrypt(json.dumps([owner, provider, ident, fields], separators=(",", ":")).encode("utf-8"))

    def decrypt_account(self, owner, provider, ident, data):
        try:
            stored_owner, stored_provider, stored_id, fields = json.loads(self.cipher.decrypt(data))
            if (stored_owner, stored_provider, stored_id) == (owner, provider, ident):
                return fields
        except (InvalidToken, ValueError, TypeError):
            pass
        raise StorageError("Could not decrypt the saved mailboxes. Check the Railway data key.")


class ProfileData:
    """The save adapter for one user's active Gmail and Outlook readers."""

    def __init__(self, repository, owner, invalidate):
        self.repository = repository
        self.owner = owner
        self.invalidate = invalidate
        self.lock = threading.Lock()
        self.document = repository.profiles.find_one({"_id": owner, "enabled": True})
        if not self.document:
            raise ProfileChanged("This Maildesk user is unavailable.")
        self.revisions = {name: self.document[f"{name}_revision"] for name in ("gmail", "outlook")}

    def accounts(self, provider):
        collection = self.document.get(f"{provider}_accounts", {})
        return {ident: self.repository.decrypt_account(self.owner, provider, ident, data)
                for ident, data in collection.items()}

    def settings(self, provider, default):
        return self.document.get(f"{provider}_settings", default)

    def update(self, provider, records=None, removed=(), settings=None):
        from pymongo.errors import PyMongoError

        collection = f"{provider}_accounts"
        revision = f"{provider}_revision"
        values = {f"{collection}.{ident}": self.repository.encrypt_account(self.owner, provider, ident, fields)
                  for ident, fields in (records or {}).items()}
        if settings is not None:
            values[f"{provider}_settings"] = settings
        unset = {f"{collection}.{ident}": "" for ident in removed}
        if not (values or unset):
            return
        update = {"$inc": {revision: 1}}
        if values:
            update["$set"] = values
        if unset:
            update["$unset"] = unset
        with self.lock:
            expected = self.revisions[provider]
            try:
                changed = self.repository.profiles.update_one(
                    {"_id": self.owner, revision: expected, "enabled": True}, update,
                ).matched_count
            except PyMongoError as error:
                # The server might have applied a write before the connection failed.
                self.invalidate()
                raise StorageError("Could not confirm the save in MongoDB. Reload Maildesk.") from error
            if not changed:
                self.invalidate()
                raise ProfileChanged("This profile changed. Reload Maildesk to reconnect.")
            self.revisions[provider] += 1


class SavedGmailStore:
    def __init__(self, profile):
        self.profile = profile

    def load(self):
        accounts = self.profile.accounts("gmail")
        inboxes = {ident: {"uidvalidity": None, "lastSync": None, "messages": {}} for ident in accounts}
        return accounts, inboxes, self.profile.settings("gmail", 1)

    def update(self, **values):
        try:
            self.profile.update("gmail", **values)
        except StorageError as error:
            raise StoreError(str(error)) from error

    def save_accounts(self, accounts):
        self.update(records=accounts)

    def remove_accounts(self, identifiers):
        self.update(removed=identifiers)

    def save_settings(self, sync_minutes):
        self.update(settings=sync_minutes)

    def save_inbox(self, account_id, uidvalidity, last_sync, messages):
        # Maildesk already keeps the ten recent messages in the active reader.
        pass


OUTLOOK_COLUMNS = ("email", "client_id", "refresh_token", "enabled", "note", "credential_version")


def restore_outlook(reader, profile):
    accounts = profile.accounts("outlook")
    fields = ", ".join(OUTLOOK_COLUMNS)
    placeholders = ", ".join("?" for _ in range(1 + len(OUTLOOK_COLUMNS)))
    with closing(reader.connect_db()) as db, db:
        db.executemany(
            f"INSERT INTO accounts (id, {fields}) VALUES ({placeholders})",
            [(int(ident), *(account[column] for column in OUTLOOK_COLUMNS)) for ident, account in accounts.items()],
        )
        db.executescript("""
            CREATE TABLE profile_account_changes (id INTEGER PRIMARY KEY);
            CREATE TRIGGER profile_account_add AFTER INSERT ON accounts BEGIN
                INSERT OR IGNORE INTO profile_account_changes VALUES (NEW.id);
            END;
            CREATE TRIGGER profile_account_update AFTER UPDATE OF email, client_id, refresh_token, enabled,
                note, credential_version ON accounts BEGIN
                INSERT OR IGNORE INTO profile_account_changes VALUES (NEW.id);
            END;
            CREATE TRIGGER profile_account_remove AFTER DELETE ON accounts BEGIN
                INSERT OR IGNORE INTO profile_account_changes VALUES (OLD.id);
            END;
        """)
    defaults = reader.load_settings()
    settings = defaults | profile.settings("outlook", {})
    settings_lock = threading.Lock()

    def load_settings():
        with settings_lock:
            return settings.copy()

    def save_settings(updated):
        with settings_lock:
            profile.update("outlook", settings=updated)
            settings.update(updated)

    class SavedOutlookConnection(sqlite3.Connection):
        def commit(self):
            if not self.in_transaction:
                return super().commit()
            rows = self.execute(
                f"SELECT c.id, a.{', a.'.join(OUTLOOK_COLUMNS)} FROM profile_account_changes c "
                "LEFT JOIN accounts a ON a.id=c.id"
            ).fetchall()
            if not rows:
                return super().commit()
            saved = {str(row[0]): dict(zip(OUTLOOK_COLUMNS, row[1:])) for row in rows if row[1] is not None}
            removed = [str(row[0]) for row in rows if row[1] is None]
            try:
                self.execute("DELETE FROM profile_account_changes")
                profile.update("outlook", records=saved, removed=removed)
            except StorageError as error:
                self.rollback()
                raise sqlite3.OperationalError(str(error)) from error
            try:
                super().commit()
            except sqlite3.Error:
                # The persistent copy is newer. Rebuild the runtime before its next use.
                profile.invalidate()
                raise

        def __exit__(self, exc_type, exc_value, traceback):
            if exc_type is None:
                self.commit()
                return False
            return super().__exit__(exc_type, exc_value, traceback)

    reader.DB_CONNECTION = SavedOutlookConnection
    reader.app.config["MAILDESK_SAVED_PROFILE"] = True
    reader.load_settings = load_settings
    reader.save_settings = save_settings
