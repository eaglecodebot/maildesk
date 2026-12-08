"""Run both Maildesk readers and open the local chooser."""

import argparse
import sqlite3
import threading
import webbrowser

from Maildesk_Gmail import server as gmail
from Maildesk_Outlook import app as outlook


def main():
    parser = argparse.ArgumentParser(description="Start Gmail and Outlook in Maildesk.")
    parser.add_argument("--no-browser", action="store_true", help="Print the home address without opening a browser.")
    args = parser.parse_args()
    home_url = f"http://{outlook.HOST}:{outlook.PORT}/"
    outlook.app.config["MAILDESK_COMBINED"] = True
    outlook.app.register_blueprint(gmail.gmail, url_prefix="/gmail")

    try:
        with outlook.reader_server() as server, gmail.running_reader(outlook.app):
            print(f"Maildesk home: {home_url}\nPress Ctrl+C to stop both readers.", flush=True)
            if not args.no_browser:
                threading.Thread(target=webbrowser.open, args=(home_url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, gmail.StoreError, sqlite3.Error) as error:
        parser.exit(1, f"Maildesk could not start: {error}\n")


if __name__ == "__main__":
    main()
