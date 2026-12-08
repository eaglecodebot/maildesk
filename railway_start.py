"""Serve the desktop readers with temporary, tab-scoped data on Railway."""

import os
import re
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

from waitress import serve
from werkzeug.wrappers import Request, Response
from werkzeug.wsgi import ClosingIterator

from Maildesk_Gmail import server as gmail
from Maildesk_Outlook import app as outlook


TAB_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
INACTIVE_SECONDS = 600
NAVIGATION_SECONDS = 8
MAX_TABS = 16
PUBLIC_PAGES = {"/", "/home", "/outlook", "/outlook/", "/settings", "/outlook/settings", "/gmail", "/gmail/", "/gmail/settings"}
OUTLOOK_SETTINGS = {"/settings", "/outlook/settings"}
OUTLOOK_ASSETS = {"account_import.js", "account_removal.js", "home.css", "maildesk.css", "outlook.css", "outlook.js", "outlook.svg"}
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


class Tab:
    def __init__(self, page):
        self.page = page
        self.expires = time.monotonic() + INACTIVE_SECONDS
        self.requests = 0
        self.resources = ExitStack()
        self.reader = None

    def start(self):
        reader = new_outlook()
        with ExitStack() as resources:
            # Keep the original SQLite locking and worker behavior in Linux tmpfs.
            workspace = Path(resources.enter_context(TemporaryDirectory(prefix="maildesk-", dir="/dev/shm")))
            reader.DB_PATH = workspace / "outlook.db"
            reader.SETTINGS_FILE = workspace / "settings.json"
            reader.PROXIES_FILE = workspace / "proxies.txt"
            reader.init_db()
            resources.enter_context(gmail.running_reader(reader.app, workspace / "gmail.db"))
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


class HostedMaildesk:
    def __init__(self, public_app):
        self.public_app = public_app
        self.tabs = {}
        self.closing = set()
        self.lock = threading.Lock()
        self.finished = threading.Event()
        self.reaper = threading.Thread(target=self.reap, daemon=True, name="tab-expiry")
        self.reaper.start()

    def reap(self):
        while not self.finished.wait(1):
            with self.lock:
                now = time.monotonic()
                expired = [key for key, tab in self.tabs.items() if tab.expires <= now]
                for key in expired:
                    tab = self.tabs.pop(key)
                    tab.stop()
                    self.closing.add(tab)
                ready = [tab for tab in self.closing if not tab.requests]
                for tab in ready:
                    tab.requests = -1  # Claim the cleanup exactly once.
                    threading.Thread(target=self.cleanup, args=(tab,), daemon=True).start()

    def cleanup(self, tab):
        try:
            tab.resources.close()
        finally:
            with self.lock:
                self.closing.discard(tab)

    def close(self):
        self.finished.set()
        self.reaper.join()
        with self.lock:
            tabs = list(self.tabs.values())
            self.tabs.clear()
        for tab in tabs:
            tab.stop()
        for tab in tabs:
            tab.resources.close()

    def __call__(self, environ, start_response):
        request = Request(environ)
        path = request.path
        assets = (path.startswith("/static/") and path[8:] in OUTLOOK_ASSETS or
                  path.startswith("/gmail/") and path[7:] in gmail.ASSETS or path == "/_tab/client.js")
        settings_api = path in OUTLOOK_SETTINGS and request.headers.get("X-Requested-With") == "XMLHttpRequest"
        # A link from another site can open the public templates. Mailbox data,
        # settings requests and session lifecycle actions still go through the checks below.
        if request.method in {"GET", "HEAD"} and (assets or (path in PUBLIC_PAGES and not settings_api)):
            return self.public_app(environ, start_response)

        origin = request.headers.get("Origin")
        if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"} or (
            origin and origin != request.host_url.rstrip("/")
        ):
            return Response(status=403)(environ, start_response)

        key = request.headers.get("X-Maildesk-Tab", "")
        page = request.headers.get("X-Maildesk-Page", "")
        if not TAB_ID.fullmatch(key) or not TAB_ID.fullmatch(page):
            return Response(status=404)(environ, start_response)

        with self.lock:
            now = time.monotonic()
            tab = self.tabs.get(key)
            if tab is not None and tab.expires <= now:
                self.tabs.pop(key)
                tab.stop()
                self.closing.add(tab)
                tab = None
            if path == "/_tab/attach" and request.method == "POST":
                if tab is None:
                    if len(self.tabs) + len(self.closing) >= MAX_TABS:
                        return self.status(503)(environ, start_response)
                    tab = self.tabs[key] = Tab(page)
                tab.page = page
                tab.expires = now + INACTIVE_SECONDS
                return self.status(204)(environ, start_response)
            if tab is None or tab.page != page:
                return self.status(410)(environ, start_response)
            if path == "/_tab/detach" and request.method == "POST":
                tab.expires = now + NAVIGATION_SECONDS
                return self.status(204)(environ, start_response)
            if path == "/_tab/alive" and request.method == "POST":
                # A heartbeat sent just before navigating may arrive after detach.
                if tab.expires > now + NAVIGATION_SECONDS:
                    tab.expires = now + INACTIVE_SECONDS
                return self.status(204)(environ, start_response)
            if tab.expires <= now + NAVIGATION_SECONDS:
                return self.status(410)(environ, start_response)
            if tab.reader is None:
                tab.start()
            tab.expires = now + INACTIVE_SECONDS
            tab.requests += 1

        def release():
            with self.lock:
                tab.requests -= 1

        try:
            return ClosingIterator(tab.reader.app.wsgi_app(environ, start_response), release)
        except BaseException:
            release()
            raise

    @staticmethod
    def status(code):
        return Response(status=code, headers={"Cache-Control": "no-store"})


def create_hosted_maildesk():
    reader = new_outlook()
    reader.app.config["MAILDESK_RAILWAY_PUBLIC"] = True

    @reader.app.get("/_tab/client.js")
    def tab_client():
        return reader.app.send_static_file("railway_tab.js")

    return HostedMaildesk(reader.app.wsgi_app)


def main():
    # Multipart or Waitress request buffers may spill to temporary files.
    with TemporaryDirectory(prefix="maildesk-requests-", dir="/dev/shm") as scratch:
        tempfile.tempdir = scratch
        hosted = create_hosted_maildesk()
        try:
            serve(hosted, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), threads=24,
                  max_request_body_size=outlook.app.config["MAX_CONTENT_LENGTH"], trusted_proxy="*",
                  trusted_proxy_headers={"x-forwarded-proto"})
        finally:
            hosted.close()


if __name__ == "__main__":
    main()
