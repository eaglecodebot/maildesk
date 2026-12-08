"""Locate delimited account entries in pasted or uploaded text."""

import re


SEPARATORS = ("----", "|", ":")
CLIENT_ID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
# Four hyphens terminate a domain label because they are also a field separator.
DOMAIN_LABEL = r"[a-z0-9](?:[a-z0-9]|-(?!---)){0,62}"
ACCOUNT_START = re.compile(
    rf"(?<![\w.@%+-])(?P<email>[a-z0-9][a-z0-9.!#$%&'*+/=?^_`{{}}~-]{{0,63}}"
    rf"\\?@(?:{DOMAIN_LABEL}\.)+{DOMAIN_LABEL})[>\"'`]?[ \t]*(?P<sep>----|\||:)",
    re.IGNORECASE | re.ASCII,
)


def account_entries(text):
    """Yield the address, separator, and remaining fields of each candidate."""
    for line in text.splitlines():
        previous = None
        for match in ACCOUNT_START.finditer(line):
            if previous:
                yield fields(previous, line[previous.end():match.start()])
            previous = match
        if previous:
            yield fields(previous, line[previous.end():])


def fields(match, tail):
    address = match["email"].replace(r"\@", "@")
    return address, match["sep"], tail.strip()
