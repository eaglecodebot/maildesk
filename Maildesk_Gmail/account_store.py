"""Store Gmail accounts, settings, and recent messages in one SQLite database."""

import ctypes
import json
import os
import sqlite3
from contextlib import closing, contextmanager


class StoreError(Exception):
    pass


def windows_protect(data, decrypt=False):
    # The default DPAPI scope is the current Windows user. Flag 1 disallows UI.
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(data), buffer)
    output = Blob()
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    description_type = ctypes.c_void_p if decrypt else wintypes.LPCWSTR
    function.argtypes = [
        ctypes.POINTER(Blob), description_type, ctypes.POINTER(Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob),
    ]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        local_free(output.data)


class AccountStore:
    def __init__(self, path):
        self.path = path
        message = "Could not open Maildesk_Gmail/monitor.db. Check that the app folder is writable."
        # Set owner-only permissions on POSIX before SQLite writes any mailbox data.
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        except OSError as error:
            raise StoreError(message) from error

        with self.connect(message) as db:
            db.executescript("""
                PRAGMA journal_mode = DELETE;
                BEGIN;
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    password BLOB NOT NULL,
                    uidvalidity BLOB,
                    last_sync TEXT
                );
                CREATE TABLE IF NOT EXISTS messages (
                    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                    uid TEXT NOT NULL,
                    content TEXT NOT NULL,
                    PRIMARY KEY (account_id, uid)
                );
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    sync_minutes INTEGER NOT NULL DEFAULT 1 CHECK (sync_minutes BETWEEN 1 AND 120)
                );
                INSERT OR IGNORE INTO settings (id) VALUES (1);
                COMMIT;
            """)

    @contextmanager
    def connect(self, message):
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA secure_delete = ON")
                db.execute("PRAGMA temp_store = MEMORY")
                yield db
        except (sqlite3.Error, OSError, ValueError) as error:
            raise StoreError(message) from error

    def load(self):
        accounts, inboxes = {}, {}
        with self.connect("Could not read the Gmail database. On Windows, use the desktop user who saved it.") as db:
            db.execute("BEGIN")
            (sync_minutes,) = db.execute(
                "SELECT sync_minutes FROM settings WHERE id = 1"
            ).fetchone()
            for account_id, email, saved, uidvalidity, last_sync in db.execute(
                "SELECT id, email, password, uidvalidity, last_sync FROM accounts ORDER BY rowid"
            ):
                password = windows_protect(saved, decrypt=True) if os.name == "nt" else saved
                accounts[account_id] = {"email": email, "password": password.decode("utf-8")}
                inboxes[account_id] = {"uidvalidity": uidvalidity, "lastSync": last_sync, "messages": {}}
            for account_id, uid, content in db.execute("SELECT account_id, uid, content FROM messages"):
                inboxes[account_id]["messages"][uid] = json.loads(content)
        return accounts, inboxes, sync_minutes

    def save_accounts(self, records):
        with self.connect("Could not save the Gmail accounts.") as db:
            for account_id, record in records.items():
                password = record["password"].encode("utf-8")
                if os.name == "nt":
                    password = windows_protect(password)
                db.execute("""
                    INSERT INTO accounts (id, email, password) VALUES (?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET email = excluded.email, password = excluded.password
                """, (account_id, record["email"], password))

    def remove_accounts(self, ids):
        with self.connect("Could not remove the selected Gmail accounts.") as db:
            db.executemany("DELETE FROM accounts WHERE id = ?", ((account_id,) for account_id in ids))

    def save_settings(self, sync_minutes):
        with self.connect("Could not save your Gmail sync settings.") as db:
            db.execute("UPDATE settings SET sync_minutes = ? WHERE id = 1", (sync_minutes,))

    def save_inbox(self, account_id, uidvalidity, last_sync, messages):
        """Pass messages=None when only the sync timestamp needs updating."""
        with self.connect("Could not save recent Gmail messages. Check that the app folder is writable.") as db:
            db.execute(
                "UPDATE accounts SET uidvalidity = ?, last_sync = ? WHERE id = ?",
                (uidvalidity, last_sync, account_id),
            )
            if messages is not None:
                db.execute("DELETE FROM messages WHERE account_id = ?", (account_id,))
                db.executemany(
                    "INSERT INTO messages (account_id, uid, content) VALUES (?, ?, ?)",
                    ((account_id, uid, json.dumps(message)) for uid, message in messages.items()),
                )
