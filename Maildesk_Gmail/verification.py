"""Recognize verification codes and links in received mail."""

import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlsplit


MAX_BODY_CHARS = 40_000

URL_PATTERN = re.compile(r"https://[^\s<>\x22\x27]+", re.I)

CODE_LABEL = (
    r"(?:(?:verification|confirmation|security|authentication|activation|access|log[- ]?in|"
    r"sign[- ]?(?:in|up)|pass(?:word)?[- ]?reset|one[- ‐‑]time|single[- ]use|temporary|"
    r"2fa|mfa|two[- ]factor|(?:two|2)[- ]step|(?:[4-8]|four|five|six|seven|eight)[- ‐‑]digit)"
    r"(?:\s+(?:code|pin|passcode))|(?:one[- ‐‑]time|temporary)\s+password|"
    r"otp(?:\s+code)?|passcode|your[ \t]+pin(?:[ \t]+code)?)"
)
CODE_VALUE = (
    r"(?<![\w@])(?:\d{3}[ -]\d{3}|\d{4}[ -]\d{4}|"
    r"(?:\d[ \u00a0]){3,7}\d|\d{4,8}|[A-Za-z0-9][A-Za-z0-9-]{3,8}[A-Za-z0-9])"
    r"(?![\w@-])"
)
CAPTURED_CODE = rf"(?P<value>{CODE_VALUE})"
AUTH_ACTION = r"verify|confirm|activate|authenticate|sign[- ]?(?:in|up)|log[- ]?in|reset\s+(?:your\s+)?password"
CODE_SEPARATOR = r"[ \t]*[:=–—-]?[ \t]*(?:\n[ \t]*){0,2}[\[(]?"
CODE_PATTERNS = [
    re.compile(rf"(?i:\b{CODE_LABEL}\b(?:[ \t]+for[ \t]+[^:\n]{{1,45}}?(?:[ \t]+is\b|(?=[ \t]*:))|"
               rf"[ \t]+(?:is|to use))?){CODE_SEPARATOR}{CAPTURED_CODE}"),
    re.compile(rf"{CAPTURED_CODE}[ \t]+(?i:(?:is|as)\s+(?:your|the)\s+"
               rf"(?:[\w.&-]+[ \t]+){{0,3}}?(?:{CODE_LABEL}|pin|code\s+to\s+(?:{AUTH_ACTION}))\b)"),
    re.compile(rf"(?i:\b(?:use|enter|type)\s+(?:(?:the\s+)?(?:code|pin|passcode)\s+)?)"
               rf"{CAPTURED_CODE}(?i:\s+to\s+(?:{AUTH_ACTION})\b)"),
    re.compile(rf"(?i:\b(?:use|enter|type)\s+(?:(?:this|the|following|your)\s+){{0,2}}"
               rf"(?:{CODE_LABEL}|code|pin)\s+(?:below\s+)?to\s+(?:{AUTH_ACTION})\b)"
               rf"[^.!:\n]{{0,85}}[.!]?{CODE_SEPARATOR}{CAPTURED_CODE}"),
]
CODE_TOKEN = re.compile(CODE_VALUE)
GENERIC_CODE = re.compile(
    rf"(?i:\b(?:your\s+)?(?:code|pin)\b(?:[ \t]+is)?){CODE_SEPARATOR}{CAPTURED_CODE}"
)
PIN_SUBJECT = re.compile(r"^\s*PIN(?:[ \t]+is)?[ \t]*[:=–—-]?[ \t]*(?P<value>[0-9]{4,8})[.!]?\s*$", re.I)
VERIFY_INTENT = (
    r"(?:(?:verify|confirm)\s+(?:(?:your|my|this|the)\s+)?(?:new\s+)?"
    r"(?:e[- ]?mail(?: address)?|account|identity|registration|sign[- ]?in|log[- ]?in)"
    r"|(?:verify|confirm)\s+(?:it['’]s|it is)\s+(?:you|me)"
    r"|activate\s+(?:(?:your|my|the)\s+)?account"
    r"|(?:finish|complete)\s+(?:your\s+)?(?:registration|signing up|sign[- ]?up|account setup))"
)
CODE_CONTEXT = re.compile(
    rf"\b(?:{VERIFY_INTENT}|{CODE_LABEL}|email verification|verify|verification|"
    rf"one[- ]time|new\s+(?:sign[- ]?in|log[- ]?in)|reset\s+(?:your\s+)?password)\b", re.I
)
LINK_SUBJECT = re.compile(rf"\b(?:{VERIFY_INTENT}|email (?:verification|confirmation)|account activation)\b", re.I)
SIGN_IN_LINK = re.compile(r"\b(?:magic|passwordless|one[- ]time (?:sign[- ]?in|log[- ]?in)|sign[- ]?in|log[- ]?in)\s+link\b", re.I)
LINK_TARGET = r"(?:the|this) (?:following )?(?:button|link)(?: below)?"
LINK_CONTROL = (
    rf"(?:(?:click|tap|select|open|visit|follow)(?:\s+(?:here|{LINK_TARGET}))?"
    rf"|(?:copy(?: and paste)?|paste)\s+{LINK_TARGET}(?:\s+(?:in|into)\s+(?:a|the|your) browser"
    rf"(?:['’]s address bar)?)?)"
)
LINK_ACTION = re.compile(
    rf"(?:(?:please|yes,?)\s+)?(?:"
    rf"(?:{LINK_CONTROL}\s+to\s+)?(?:{VERIFY_INTENT}|verify|"
    rf"(?:use\s+)?(?:your\s+)?(?:magic|passwordless|sign[- ]?in|log[- ]?in)\s+link)"
    rf"(?:\s+(?:now|here|below|(?:to|and) continue))?"
    rf"|to\s+{VERIFY_INTENT},?\s+(?:please\s+)?{LINK_CONTROL}"
    rf")[.!:…]*", re.I
)
ADDRESS_LINK_ACTION = re.compile(
    rf"to\s+(?:confirm|verify)\s+(?:the|this|your)\s+address,?\s+(?:please\s+)?{LINK_CONTROL}[.!:…]*", re.I
)
EXCLUDED_LINK = re.compile(
    r"\b(?:unsubscribe|privacy|preferences|terms|support|help|view in browser|"
    r"manage notifications|opt out|did not request|didn['’]t request|"
    r"report (?:suspicious |this )?activity|(?:wasn['’]t|was not) (?:me|you)|"
    r"(?:reset|change|forgot(?:ten)?|update|recover)(?: \w+){0,3} passwords?|"
    r"(?:passwords?|accounts?) (?:reset|change|recovery)|recover (?:your |my )?account)\b", re.I
)
SETTINGS_LINK = re.compile(r"\b(?:settings|psettings)\b", re.I)
EMAIL_VERIFY_ROUTES = {
    "verifyemail", "verifyemailaddress", "emailverify", "emailverification",
    "emailconfirmation", "confirmemail", "confirmemailaddress",
}
VERIFY_ROUTES = {
    "verify", "verifyaccount", "verifyidentity", "confirmaccount", "confirmidentity",
    "confirmregistration", "verifyregistration", "activateaccount", "accountactivation",
    "magiclink", "passwordlesslogin", "signinlink", "loginlink",
} | EMAIL_VERIFY_ROUTES
RECOVERY_ROUTES = {
    "reset", "recover", "recovery", "forgot", "forgotpassword", "resetpassword", "passwordreset",
    "changepassword", "passwordchange", "pinreset", "resetpin", "resetpasscode",
}
AMBIGUOUS_ROUTES = {"confirm", "confirmation", "activate", "activation", "validate"}
ACTION_FIELDS = {"action", "mode", "purpose", "type"}
LINK_FIELDS = {"url", "u", "link", "next", "continue", "redirect", "redirecturl", "redirecturi",
               "target", "dest", "destination", "returnto", "returnurl"}
VERIFY_FIELDS = {"emailverificationtoken", "emailconfirmationtoken", "verifyemailtoken", "accountactivationtoken"}
TOKEN_FIELDS = {"token", "code", "verificationcode", "verificationtoken", "confirmationtoken", "activationtoken", "key", "oobcode"}


class HTMLMail(HTMLParser):
    """Keep readable text and anchor destinations without rendering any email HTML."""

    blocks = {"article", "blockquote", "br", "div", "h1", "h2", "h3", "hr", "li", "p", "section", "table", "tr"}
    ignored = {"head", "noscript", "script", "style", "template", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.fragments = []
        self.anchors = []
        self.anchor = None
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in self.ignored:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in self.blocks:
            self.fragments.append("\n")
        if tag in {"td", "th"}:
            self.fragments.append(" ")
        if tag == "a":
            self.handle_endtag("a")
            attributes = dict(attrs)
            href = attributes.get("href")
            if href and len(href) <= 4096:
                self.anchor = (href, attributes.get("aria-label") or attributes.get("title") or "", [])
        if tag == "img" and self.anchor:
            alt = dict(attrs).get("alt")
            if alt:
                self.anchor[2].append(alt)

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag in self.blocks:
            self.fragments.append("\n")
        if tag == "a" and self.anchor:
            url, fallback_label, fragments = self.anchor
            label = " ".join("".join(fragments).split()) or fallback_label
            self.anchors.append((url, label))
            self.anchor = None

    def handle_data(self, data):
        if self.hidden:
            return
        data = re.sub(r"\s+", " ", data)
        self.fragments.append(data)
        if self.anchor:
            self.anchor[2].append(data)


def clean_body(value):
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b\u200c\u200d\ufeff]", "", value)
    value = "\n".join(line.strip() for line in value.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", value).strip()[:MAX_BODY_CHARS]


def safe_url(raw):
    raw = raw.strip()
    if len(raw) > 4096 or any(ord(char) < 33 or char == "\\" for char in raw):
        return None
    try:
        parts = urlsplit(raw)
        if parts.scheme.lower() == "https" and parts.hostname and not parts.username and not parts.password:
            return raw, parts
    except ValueError:
        pass
    return None


def link_words(value):
    separated = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", value)
    return re.sub(r"[^\w'’]+|_", " ", separated).strip()


def link_id(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def verification_links(subject, bodies, anchors):
    candidates = list(anchors)
    for body in bodies:
        for hit in URL_PATTERN.finditer(body):
            # A plain-text URL can follow an instruction on the same line or the previous one.
            start = body.rfind("\n", 0, hit.start()) + 1
            label = body[start:hit.start()].strip()
            if not label:
                preceding = body[:start].rstrip()
                label = preceding.rsplit("\n", 1)[-1]
            candidates.append((hit.group().rstrip(".,);!]}>"), label))

    links = {}
    excluded = set()
    verification_message = bool(LINK_SUBJECT.search(subject))
    email_subject = verification_message and bool(re.search(r"\be[- ]?mail\b", subject, re.I))
    sign_in_message = bool(SIGN_IN_LINK.search(subject))
    for raw_url, label in candidates:
        result = safe_url(raw_url)
        if not result:
            continue
        url, parts = result
        path = unquote(parts.path)
        segments = [link_id(segment) for segment in path.split("/") if segment]
        routes = set(segments)
        email_route = bool(routes & EMAIL_VERIFY_ROUTES) or any(
            section in {"email", "emailaddress"} and action in {"confirm", "confirmation", "verify", "verification"}
            for section, action in zip(segments, segments[1:])
        )
        parameters = parse_qsl(parts.query, max_num_fields=256) if parts.query.count("&") < 256 else []
        query = [(link_id(key), value) for key, value in parameters]
        actions = {link_id(value) for key, value in query if key in ACTION_FIELDS}
        # Inspect explicit action and redirect fields for recovery cues. Analytics tags
        # and generic token or code parameters are insufficient to identify verification.
        hints = [label, path, *(key for key, _ in parameters)]
        hints.extend(unquote(value) for key, value in query if key in ACTION_FIELDS or key in LINK_FIELDS)
        hints = [link_words(hint) for hint in hints]
        label = re.split(r"(?<=[.!?])\s+", " ".join(label.split()))[-1]
        if ((routes | actions) & RECOVERY_ROUTES or any(EXCLUDED_LINK.search(hint) for hint in hints)
                or (not email_route and any(SETTINGS_LINK.search(hint) for hint in hints))):
            excluded.add(url)
        elif email_route or (routes | actions) & VERIFY_ROUTES or any(key in VERIFY_FIELDS and value for key, value in query):
            links[url] = None
        elif verification_message and (routes | actions) & AMBIGUOUS_ROUTES and any(
            key in TOKEN_FIELDS and value for key, value in query
        ):
            links[url] = None
        elif (path.strip("/") or parts.query or parts.fragment) and (
            LINK_ACTION.fullmatch(label)
            or (email_subject and ADDRESS_LINK_ACTION.fullmatch(label))
            or (sign_in_message and re.fullmatch(r"(?:sign|log)[- ]?in(?: to .{1,60})?", label, re.I))
        ):
            links[url] = None
    return [url for url in links if url not in excluded][:4]


def normalized_code(value):
    code = re.sub(r"\s", "", value)
    if not re.search(r"[0-9]", code):
        return None
    return code if re.search(r"[A-Za-z]", code) else code.replace("-", "")


def verification_items(subject, body, anchors, alternate_body=""):
    bodies = [body, alternate_body] if alternate_body and alternate_body != body else [body]
    pin = PIN_SUBJECT.fullmatch(subject)
    tokens = [pin["value"]] if pin else []
    verification_subject = bool(CODE_CONTEXT.search(subject))
    for source in [subject, *bodies]:
        source = URL_PATTERN.sub(" ", source)
        for pattern in CODE_PATTERNS:
            tokens.extend(match["value"] for match in pattern.finditer(source))
        for match in GENERIC_CODE.finditer(source):
            context = source[max(0, match.start() - 90):match.end() + 90]
            if verification_subject or CODE_CONTEXT.search(context):
                tokens.append(match["value"])

    codes = list(dict.fromkeys(code for token in tokens if (code := normalized_code(token))))
    if verification_subject and not codes:
        for source in bodies:
            for line in source.splitlines()[:20]:
                token = line.strip(" *#")
                if CODE_TOKEN.fullmatch(token) and (code := normalized_code(token)):
                    codes.append(code)
                    break
            if codes:
                break
    return codes[:4], verification_links(subject, bodies, anchors)
