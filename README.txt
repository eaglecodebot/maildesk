MAILDESK — GMAIL AND OUTLOOK

Start on Windows

1. Install Python 3.10 or newer from https://www.python.org/downloads/ if needed.
2. Stop any older Maildesk Gmail or Outlook windows and extract the whole ZIP.
3. If you already use the Outlook reader, follow the transfer instructions below.
4. Double-click Start_Maildesk.bat. The first run installs Python packages.
5. Choose Gmail or Outlook at http://127.0.0.1:8782/. Both readers use port 8782.
   Use Home beside the reader name to choose a different reader in the same tab.

Keep the launcher window open while using Maildesk. Press Ctrl+C in that
window to stop both readers. If a port is busy, close any previous Maildesk
launchers before starting again. The pages are served only on this computer.

Where Maildesk saves your accounts

Gmail stores accounts, sync settings, and up to ten recent messages per account
in Maildesk_Gmail\monitor.db. A new database starts empty. Use Add accounts to
connect Gmail accounts. Windows protects App Passwords with your user account.
For future updates, stop Maildesk and keep this database in Maildesk_Gmail.

For Outlook, stop the old reader and copy its monitor.db into the new
Maildesk_Outlook folder before launch. Also copy settings.json and proxies.txt
if present. If monitor.db-wal or monitor.db-shm still exists after stopping
the old reader, copy it with monitor.db. Keep a backup of the original files.
Outlook caches up to ten recent messages per account across Inbox and Junk.

Connect accounts

Use Add accounts in the reader you want to connect. Both readers accept pasted
account entries or a text upload, including files with other text around the
account entries. Upload a file to review the formatted rows and account count
before clicking Import accounts. Gmail needs your address and a Google App
Password. Outlook uses your Outlook account entries with Microsoft OAuth
credentials.

Use the per-account refresh button or Sync all when you want an immediate
check. Both readers also use their own saved automatic sync settings.
