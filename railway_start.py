"""Serve the desktop readers with temporary, tab-scoped data on Railway."""

import json
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from urllib.parse import urlencode

from waitress import serve
from werkzeug.utils import redirect
from werkzeug.wrappers import Request, Response
from werkzeug.wsgi import ClosingIterator

from Maildesk_Gmail import server as gmail
from Maildesk_Outlook import app as outlook
from railway_portal import create_portal
from railway_profiles import (
    SIGN_IN, SIGN_OUT, USER_COOKIE, USER_LIFETIME, ProfileConfigurationError, ProfileData, ProfileRepository,
    SavedGmailStore, StorageError, restore_outlook, request_origin_allowed, set_cookie,
)


TAB_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
INACTIVE_SECONDS = 600
NAVIGATION_SECONDS = 8
MAX_TABS = 16
PUBLIC_PAGES = {"/", "/home", "/outlook", "/outlook/", "/settings", "/outlook/settings", "/gmail", "/gmail/", "/gmail/settings"}
OUTLOOK_SETTINGS = {"/settings", "/outlook/settings"}
OUTLOOK_ASSETS = {"account_import.js", "account_removal.js", "home.css", "maildesk.css", "outlook.css", "outlook.js", "outlook.svg", "portal.css"}
OUTLOOK_SOURCE = Path(outlook.__file__)
OUTLOOK_CODE = compile(OUTLOOK_SOURCE.read_bytes(), str(OUTLOOK_SOURCE), "exec")


def new_outlook():
    # Each instance needs its own desktop worker queue and SQLite paths.
    reader = ModuleType(outlook.__name__)
    reader.__package__ = outlook.__package__
    reader.__file__ = outlook.__file__
    exec(OUTLOOK_CODE, vars(reader))
    reader.app.config.update(MAILDESK_COMBINED=True, MAILDESK_RAILWAY=True)
    reader.app.register_blueprint(gmail.gmail, url_prefix="/gmail")
    return reader


class ReaderRuntime:
    def __init__(self):
        self.init_lock = threading.Lock()
        self.invalid = threading.Event()
        self.closed = threading.Event()
        self.active_requests = 0
        self.retiring = False
        self.cleaning = False
        self.resources = ExitStack()
        self.reader = None

    def start(self, repository, owner):
        reader = new_outlook()
        with ExitStack() as resources:
            workspace = Path(resources.enter_context(TemporaryDirectory(prefix="maildesk-", dir="/dev/shm")))
            reader.DB_PATH = workspace / "outlook.db"
            reader.SETTINGS_FILE = workspace / "settings.json"
            reader.PROXIES_FILE = workspace / "proxies.txt"
            reader.init_db()
            store = None
            if repository is not None:
                profile = ProfileData(repository, owner, self.invalid.set)
                restore_outlook(reader, profile)
                store = SavedGmailStore(profile)
            resources.enter_context(gmail.running_reader(reader.app, workspace / "gmail.db", store=store))
            poller = threading.Thread(target=reader.background_poller, daemon=True, name="outlook-auto-sync")
            poller.start()
            resources.callback(poller.join)
            resources.callback(reader.sync_requested.set)
            resources.callback(reader.sync_stop.set)
            self.reader = reader
            self.resources = resources.pop_all()

    def stop(self):
        if self.reader is not None:
            self.reader.sync_stop.set()
            self.reader.sync_requested.set()
            reader = self.reader.app.extensions["maildesk_gmail"]
            reader.stop.set()
            reader.schedule_changed.set()


class Tab:
    def __init__(self, page, workspace, session_id):
        self.page = page
        self.workspace = workspace
        self.session_id = session_id
        self.expires = time.monotonic() + INACTIVE_SECONDS
        self.runtime = None

    @property
    def reader(self):
        return self.runtime.reader if self.runtime else None


class HostedMaildesk:
    def __init__(self, public_app, repository=None):
        self.public_app = public_app
        self.repository = repository
        self.tabs = {}
        self.runtimes = {}
        self.lock = threading.Lock()
        self.finished = threading.Event()
        self.portal = None
        self.storage_errors = (StorageError,)
        if repository is not None:
            from pymongo.errors import PyMongoError

            self.storage_errors = (StorageError, PyMongoError)
            self.portal = create_portal(repository, PUBLIC_PAGES, self.drop_session, self.drop_profile)
        self.reaper = threading.Thread(target=self.reap, daemon=True, name="tab-expiry")
        self.reaper.start()

    def drop_session(self, session_id):
        with self.lock:
            self.tabs = {key: tab for key, tab in self.tabs.items() if tab.session_id != session_id}

    def drop_profile(self, owner):
        workspace = ("profile", owner)
        with self.lock:
            self.tabs = {key: tab for key, tab in self.tabs.items() if tab.workspace != workspace}
            runtime = self.runtimes.get(workspace)
            if runtime is not None:
                runtime.invalid.set()
                runtime.stop()

    def reap(self):
        while not self.finished.wait(1):
            with self.lock:
                current = time.monotonic()
                self.tabs = {key: tab for key, tab in self.tabs.items() if tab.expires > current}
                active = {tab.workspace for tab in self.tabs.values()}
                for key, runtime in self.runtimes.items():
                    if not runtime.retiring and (key not in active or runtime.invalid.is_set()):
                        runtime.retiring = True
                        runtime.stop()
                    if runtime.retiring and not runtime.active_requests and not runtime.cleaning:
                        runtime.cleaning = True
                        threading.Thread(target=self.cleanup, args=(key, runtime), daemon=True).start()

    def cleanup(self, key, runtime):
        try:
            runtime.resources.close()
        finally:
            with self.lock:
                self.runtimes.pop(key, None)
                runtime.closed.set()

    def close(self):
        self.finished.set()
        self.reaper.join()
        with self.lock:
            runtimes = list(self.runtimes.values())
            self.tabs.clear()
        for runtime in runtimes:
            runtime.stop()
            if runtime.cleaning:
                runtime.closed.wait()
            else:
                runtime.resources.close()

    def __call__(self, environ, start_response):
        try:
            return self.dispatch(Request(environ), environ, start_response)
        except self.storage_errors:
            return self.unavailable()(environ, start_response)

    def dispatch(self, request, environ, start_response):
        path = request.path
        if self.portal and path in {SIGN_IN, SIGN_OUT, self.repository.admin_path}:
            return self.portal(environ, start_response)

        assets = (path.startswith("/static/") and path[8:] in OUTLOOK_ASSETS or
                  path.startswith("/gmail/") and path[7:] in gmail.ASSETS or path == "/_tab/client.js")
        settings_api = path in OUTLOOK_SETTINGS and request.headers.get("X-Requested-With") == "XMLHttpRequest"
        if request.method in {"GET", "HEAD"}:
            if assets:
                return self.public_app(environ, start_response)
            if path in PUBLIC_PAGES and not settings_api:
                return self.open_page(request, environ, start_response)

        key = request.headers.get("X-Maildesk-Tab", "")
        page = request.headers.get("X-Maildesk-Page", "")
        has_tab = TAB_ID.fullmatch(key) and TAB_ID.fullmatch(page)
        if self.repository is not None and request.method in {"GET", "HEAD"} and not has_tab:
            return self.status(404)(environ, start_response)
        if not request_origin_allowed(request):
            return self.status(403)(environ, start_response)
        if not has_tab:
            return self.status(404)(environ, start_response)
        session = None
        if self.repository is not None:
            session = self.repository.get_session(request, "user") if request.is_secure else None
            if session is None:
                return self.status(401)(environ, start_response)

        result, runtime = self.tab_request(request, key, page, session)
        if result is not None:
            if (session and path == "/_tab/alive" and result.status_code == 204 and
                    self.repository.renew_user(session)):
                set_cookie(result, USER_COOKIE, request.cookies[USER_COOKIE], USER_LIFETIME)
            return result(environ, start_response)

        def release():
            with self.lock:
                runtime.active_requests -= 1

        try:
            with runtime.init_lock:
                if runtime.reader is None and not runtime.invalid.is_set():
                    runtime.start(self.repository, session["owner"] if session else None)
                if runtime.invalid.is_set():
                    runtime.stop()
                    return ClosingIterator(self.unavailable()(environ, start_response), release)
            return ClosingIterator(runtime.reader.app.wsgi_app(environ, start_response), release)
        except BaseException:
            release()
            raise

    def open_page(self, request, environ, start_response):
        if self.repository is None:
            return self.public_app(environ, start_response)
        session = self.repository.get_session(request, "user") if request.is_secure else None
        if not session:
            response = redirect(SIGN_IN + "?" + urlencode({"next": request.path}), 303)
            response.headers["Cache-Control"] = "no-store"
            return response(environ, start_response)
        if not self.repository.renew_user(session):
            return self.public_app(environ, start_response)

        renewed = Response()
        set_cookie(renewed, USER_COOKIE, request.cookies[USER_COOKIE], USER_LIFETIME)

        def refresh(status, headers, exc_info=None):
            return start_response(status, headers + [("Set-Cookie", renewed.headers["Set-Cookie"])], exc_info)

        return self.public_app(environ, refresh)

    def tab_request(self, request, key, page, session):
        session_id = session["_id"] if session else None
        with self.lock:
            current = time.monotonic()
            tab = self.tabs.get(key)
            if tab is not None and (tab.expires <= current or tab.session_id != session_id):
                del self.tabs[key]
                tab = None
            if request.path == "/_tab/attach" and request.method == "POST":
                if tab is None:
                    if session is None and len(self.tabs) >= MAX_TABS:
                        return self.unavailable(), None
                    workspace = ("profile", session["owner"]) if session else ("tab", secrets.token_hex(16))
                    tab = self.tabs[key] = Tab(page, workspace, session_id)
                tab.page = page
                tab.expires = current + INACTIVE_SECONDS
                return self.status(204), None

            if tab is None or tab.page != page:
                return self.status(410), None
            if request.path == "/_tab/detach" and request.method == "POST":
                tab.expires = current + NAVIGATION_SECONDS
                return self.status(204), None
            if request.path == "/_tab/alive" and request.method == "POST":
                if tab.expires > current + NAVIGATION_SECONDS:
                    tab.expires = current + INACTIVE_SECONDS
                return self.status(204), None
            if tab.expires <= current + NAVIGATION_SECONDS:
                return self.status(410), None

            workspace = tab.workspace
            runtime = self.runtimes.get(workspace)
            if runtime is None:
                if len(self.runtimes) >= MAX_TABS:
                    return self.unavailable(), None
                runtime = self.runtimes[workspace] = ReaderRuntime()
            if runtime.retiring or runtime.invalid.is_set():
                return self.unavailable(), None
            tab.runtime = runtime
            tab.expires = current + INACTIVE_SECONDS
            runtime.active_requests += 1
            return None, runtime

    @staticmethod
    def status(code):
        return Response(status=code, headers={"Cache-Control": "no-store"})

    @staticmethod
    def unavailable():
        return Response(json.dumps({"error": "Saved accounts are temporarily unavailable. Try again shortly."}),
                        status=503, mimetype="application/json", headers={"Cache-Control": "no-store"})


def create_hosted_maildesk(repository=None):
    reader = new_outlook()
    reader.app.config.update(MAILDESK_RAILWAY_PUBLIC=True, MAILDESK_PROFILES=repository is not None)

    @reader.app.get("/_tab/client.js")
    def tab_client():
        return reader.app.send_static_file("railway_tab.js")

    return HostedMaildesk(reader.app.wsgi_app, repository)


def main():
    try:
        repository = ProfileRepository.from_environment()
    except ProfileConfigurationError as error:
        raise SystemExit(f"Maildesk configuration: {error}") from None
    # Multipart or Waitress request buffers may spill to temporary files.
    with TemporaryDirectory(prefix="maildesk-requests-", dir="/dev/shm") as scratch:
        tempfile.tempdir = scratch
        hosted = create_hosted_maildesk(repository)
        try:
            serve(hosted, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), threads=24,
                  max_request_body_size=outlook.app.config["MAX_CONTENT_LENGTH"], trusted_proxy="*",
                  trusted_proxy_headers={"x-forwarded-proto", "x-forwarded-for"})
        finally:
            hosted.close()


if __name__ == "__main__":
    main()
