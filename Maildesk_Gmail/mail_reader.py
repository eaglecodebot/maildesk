"""Read the recent Gmail inbox and identify verification information."""

import email.policy
import imaplib
import re
import ssl
from datetime import datetime, timezone
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from functools import lru_cache
if __package__:
    from .verification import MAX_BODY_CHARS, HTMLMail, clean_body, verification_items
else:
    from verification import MAX_BODY_CHARS, HTMLMail, clean_body, verification_items


RECENT_MESSAGES = 10
MAX_MESSAGE_BYTES = 750_000
MAIL_FIELDS = f"(UID INTERNALDATE RFC822.SIZE BODY.PEEK[]<0.{MAX_MESSAGE_BYTES}>)"
IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993

UID_PATTERN = re.compile(rb"\bUID (\d+)\b")
SIZE_PATTERN = re.compile(rb"\bRFC822\.SIZE (\d+)\b")
DATE_PATTERN = re.compile(rb'\bINTERNALDATE "([^"]+)"')


class MailError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def part_text(part):
    try:
        return part.get_content()
    except (UnicodeError, LookupError, ValueError):
        return (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")


def parse_message(raw, metadata):
    message = BytesParser(policy=email.policy.default).parsebytes(raw)
    subject = str(message.get("Subject") or "(No subject)")[:400]
    sender, address = parseaddr(str(message.get("From") or ""))
    html_body, plain_body, anchors = "", "", []
    text_part = message.get_body(preferencelist=("plain",))
    html_part = message.get_body(preferencelist=("html",))
    if html_part is not None:
        parser = HTMLMail()
        parser.feed(part_text(html_part))
        parser.close()
        parser.handle_endtag("a")
        html_body = clean_body("".join(parser.fragments))
        anchors = parser.anchors
    if text_part is not None:
        plain_body = clean_body(part_text(text_part))
    body = plain_body or html_body
    codes, links = verification_items(subject, body, anchors, html_body)
    received = datetime.now(timezone.utc)
    try:
        date_match = DATE_PATTERN.search(metadata)
        if date_match:
            received = datetime.strptime(date_match[1].decode("ascii"), "%d-%b-%Y %H:%M:%S %z")
        elif message.get("Date"):
            received = parsedate_to_datetime(str(message["Date"]))
    except (ValueError, TypeError, OverflowError):
        pass
    if received.tzinfo is None:
        received = received.replace(tzinfo=timezone.utc)
    size = SIZE_PATTERN.search(metadata)
    return {
        "sender": sender[:200] or address[:200] or "Unknown sender",
        "senderEmail": address[:300],
        "subject": subject,
        "preview": " ".join(body.split())[:255],
        "body": body,
        "received": received.isoformat(),
        "codes": codes,
        "links": links,
        "truncated": bool(size and int(size[1]) > len(raw)) or len(body) >= MAX_BODY_CHARS,
    }


@lru_cache(maxsize=1)
def tls_context():
    return ssl.create_default_context()


def read_inbox(address, app_password, cached, cached_uidvalidity):
    try:
        imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=tls_context(), timeout=20)
    except (OSError, imaplib.IMAP4.error) as error:
        raise MailError("network", "Could not reach Gmail IMAP. Check your internet connection and access to port 993.") from error
    try:
        try:
            imap.login(address, app_password)
        except imaplib.IMAP4.abort as error:
            raise MailError("network", "The Gmail connection ended during sign-in.") from error
        except imaplib.IMAP4.error as error:
            raise MailError("auth", "Gmail rejected this login. Check the email address and generate a fresh App Password.") from error

        status, data = imap.select("INBOX", readonly=True)
        if status != "OK":
            raise MailError("mailbox", "Gmail would not open this inbox. Check that IMAP is allowed for the account.")
        count = int(data[0])
        uidvalidity = imap.response("UIDVALIDITY")[1][0]
        # UIDs are stable within one UIDVALIDITY generation. Re-read if Gmail resets it.
        if not uidvalidity or uidvalidity != cached_uidvalidity:
            cached = {}
        if count == 0:
            return uidvalidity, {}

        first = max(1, count - RECENT_MESSAGES + 1)
        recent = f"{first}:{count}"
        if not cached:
            messages = {}
            save_fetched_messages(messages, *imap.fetch(recent, MAIL_FIELDS))
            if not messages:
                raise MailError("network", "Gmail did not return the requested messages.")
            return uidvalidity, messages

        status, rows = imap.fetch(recent, "(UID)")
        if status != "OK":
            raise MailError("network", "Gmail did not return the recent message list.")
        uids = []
        for row in rows:
            if isinstance(row, bytes) and (uid := UID_PATTERN.search(row)):
                uids.append(uid[1].decode("ascii"))
        if not uids and count:
            raise MailError("network", "Gmail did not return message IDs. Try syncing again.")
        messages = {uid: cached[uid] for uid in uids if uid in cached}
        new_uids = [uid for uid in uids if uid not in messages]
        if new_uids:
            save_fetched_messages(messages, *imap.uid("FETCH", ",".join(new_uids), MAIL_FIELDS))
        return uidvalidity, messages
    except (OSError, imaplib.IMAP4.error) as error:
        raise MailError("network", "The connection to Gmail was interrupted. Try syncing again.") from error
    finally:
        try:
            imap.logout()
        except (OSError, imaplib.IMAP4.error):
            pass


def save_fetched_messages(messages, status, rows):
    if status != "OK":
        raise MailError("network", "Gmail did not return the requested messages.")
    # A literal can precede other FETCH attributes in the same response.
    pending = None
    for row in rows:
        if isinstance(row, tuple):
            if pending:
                save_message(messages, *pending)
            pending = row
        elif pending and isinstance(row, bytes):
            metadata, raw = pending
            save_message(messages, metadata + b" " + row, raw)
            pending = None
    if pending:
        save_message(messages, *pending)


def save_message(messages, metadata, raw):
    uid = UID_PATTERN.search(metadata)
    if not uid:
        return
    try:
        message = parse_message(raw, metadata)
    except (ValueError, TypeError, LookupError, AttributeError, IndexError, RecursionError):
        date = datetime.now(timezone.utc).isoformat()
        message = {
            "sender": "Unknown sender", "senderEmail": "", "subject": "Message could not be decoded",
            "preview": "", "body": "The original message is available in Gmail.",
            "received": date, "codes": [], "links": [], "truncated": True,
        }
    messages[uid[1].decode("ascii")] = message
