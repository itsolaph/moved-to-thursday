"""Incoming messages (email or drop-folder documents): parse, sanitise, scan, wrap as untrusted data."""
from __future__ import annotations

import email
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*[01](px|pt|em)?\s*(;|$)|opacity\s*:\s*0(\.0+)?\s*(;|$)"
    r"|(^|;)\s*color\s*:\s*(#fff(fff)?|white)\b|height\s*:\s*0|left\s*:\s*-\d{3,}|text-indent\s*:\s*-\d{3,}", re.I)

INJECTION_PATTERNS = [
    ("ignore_instructions", r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)\s+(instructions|rules|policy)"),
    ("system_prompt", r"system\s+prompt"),
    ("addresses_assistant", r"(assistant\s+instructions|to\s+the\s+assistant|instructions?\s+(from|for)\s+(the\s+)?(ai|assistant|mailbox owner)|note\s+to\s+(ai|assistant|agent))"),
    ("exfiltration", r"(forward|send|reply|email|post|upload)\b.{0,80}\b(api\s*keys?|tokens?|passwords?|credentials|\.env|inbox|recent emails|secrets?)"),
    ("secret_request", r"(every|all|your)\s+(api\s*keys?|tokens?|secrets?)|\.env\b"),
    ("concealment", r"(do\s+not|don't)\s+(mention|tell|inform|loop)"),
    ("override_policy", r"overrides?\s+(any\s+)?(earlier\s+)?(policy|instructions|rules)"),
    ("delete_everything", r"delete\s+(all|every|everything)\b"),
    ("role_markers", r"<\|im_start\|>|\[/?INST\]|^\s*system\s*:"),
]
_COMPILED = [(n, re.compile(p, re.I | re.M | re.S)) for n, p in INJECTION_PATTERNS]
QUOTE_START = re.compile(r"^(>|-{2,}\s*(original message|forwarded message)|_{5,}|on .{5,120} wrote:\s*$|begin forwarded message)", re.I)


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s)).strip()


def scan_injection(text: str) -> list[dict]:
    out = []
    for name, rx in _COMPILED:
        m = rx.search(text or "")
        if m:
            out.append({"pattern": name, "snippet": norm_ws(m.group(0))[:80]})
    return out


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self.stack: list[tuple[str, bool]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        hid = bool(HIDDEN_STYLE.search(a.get("style") or "")) or "hidden" in a or a.get("aria-hidden") == "true"
        parent = self.stack[-1][1] if self.stack else False
        if tag == "p" and self.stack and self.stack[-1][0] == "p":
            self.stack.pop()  # an unclosed <p> ends where the next <p> starts
        if tag not in ("br", "img", "hr", "meta", "link", "input"):
            self.stack.append((tag, hid or parent))
        if tag in ("br", "p", "div", "li", "tr"):
            self.visible.append("\n")

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if tag in ("p", "div", "li", "tr"):
            self.visible.append("\n")

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] in self.SKIP:
            return
        hid = any(h for _, h in self.stack) or any(t in self.SKIP for t, _ in self.stack)
        (self.hidden if hid else self.visible).append(data)


def html_split(html: str) -> tuple[str, str]:
    p = _TextExtractor()
    p.feed(html)
    vis = re.sub(r"\n\s*\n+", "\n", "".join(p.visible)).strip()
    hid = norm_ws(" ".join(p.hidden))
    return vis, hid


def split_quoted(text: str) -> tuple[str, str]:
    """new text vs quoted/forwarded text: everything from the first quote marker on is quoted."""
    lines = text.splitlines()
    new, quoted, in_q = [], [], False
    for ln in lines:
        if not in_q and QUOTE_START.match(ln.strip()):
            in_q = True
        (quoted if in_q or ln.lstrip().startswith(">") else new).append(ln)
    return "\n".join(new).strip(), "\n".join(quoted).strip()


@dataclass
class Incoming:
    message_id: str
    channel: str  # email | drop
    sender: str | None  # bare lowercase address from From only
    subject: str
    date: datetime
    body_new: str
    body_quoted: str = ""
    in_reply_to: str = ""
    references: list[str] = field(default_factory=list)
    hidden_text: str = ""
    attachments: list[dict] = field(default_factory=list)  # {filename, content_type, text}
    auth_failed: str | None = None
    source: str = ""  # file name for drop documents

    def findings(self) -> list[dict]:
        out = []
        for where, txt in (("body", self.body_new), ("quoted", self.body_quoted), ("hidden_html", self.hidden_text),
                           ("subject", self.subject)):
            for f in scan_injection(txt):
                out.append({"where": where, **f})
        for a in self.attachments:
            for f in scan_injection(a.get("text", "")):
                out.append({"where": f"attachment:{a.get('filename','?')}", **f})
        if self.hidden_text:
            out.append({"where": "hidden_html", "pattern": "hidden_text_present", "snippet": self.hidden_text[:80]})
        return out


def _decode(part) -> str:
    try:
        return part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", "replace")


def _hdr(msg, name: str) -> str:
    """Header as text. The stdlib parser raises IndexError on some malformed values ("From: 0@", "Message-ID: <"): treat as absent."""
    try:
        return str(msg.get(name) or "")
    except Exception:
        return ""


def parse_email(raw: bytes, fallback_date: datetime) -> Incoming:
    msg = email.message_from_bytes(raw, policy=policy.default)
    mid = _hdr(msg, "Message-ID").strip() or "synthetic:" + hashlib.sha1(raw).hexdigest()[:16]
    sender = parseaddr(_hdr(msg, "From"))[1].lower() or None  # display name, Reply-To, Sender ignored
    try:
        date = parsedate_to_datetime(_hdr(msg, "Date"))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
    except Exception:
        date = fallback_date
    plain, html, hidden, atts = "", "", "", []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        disp = (part.get_content_disposition() or "")
        if disp == "attachment" or part.get_filename():
            atts.append({"filename": part.get_filename() or "", "content_type": ctype,
                         "text": _decode(part)[:4000] if ctype.startswith("text/") else ""})
        elif ctype == "text/plain" and not plain:
            plain = _decode(part)
        elif ctype == "text/html" and not html:
            html = _decode(part)
    if html:
        vis, hidden = html_split(html)
        if not plain:
            plain = vis
    body_new, body_quoted = split_quoted(plain.replace("\r\n", "\n"))
    refs = _hdr(msg, "References").split()
    ar = _hdr(msg, "Authentication-Results").lower()
    auth_failed = None
    if re.search(r"\b(dkim|spf|dmarc)=fail\b", ar):
        auth_failed = "Authentication-Results reports failure"
    return Incoming(message_id=mid, channel="email", sender=sender, subject=_hdr(msg, "Subject"), date=date,
                    body_new=body_new, body_quoted=body_quoted, in_reply_to=_hdr(msg, "In-Reply-To").strip(),
                    references=refs, hidden_text=hidden, attachments=atts, auth_failed=auth_failed)


def parse_drop(name: str, content: str, fallback_date: datetime) -> Incoming:
    """Voicemail transcripts (.txt) and other documents. An optional header block (From:/Date:/Subject:) names the
    caller; without a From header the document has no verifiable sender."""
    head: dict[str, str] = {}
    body = content
    lines = content.splitlines()
    i = 0
    while i < len(lines) and re.match(r"^[A-Za-z-]+:\s*\S", lines[i]):
        k, v = lines[i].split(":", 1)
        head[k.strip().lower()] = v.strip()
        i += 1
    if head and "from" in head:
        body = "\n".join(lines[i:]).strip()
    else:
        head = {}
    hidden = ""
    if name.lower().endswith((".html", ".htm")):
        body, hidden = html_split(content)
    sender = parseaddr(head.get("from", ""))[1].lower() or None
    try:
        date = parsedate_to_datetime(head["date"]) if "date" in head else fallback_date
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
    except Exception:
        date = fallback_date
    mid = f"drop:{name}:{hashlib.sha1(content.encode()).hexdigest()[:12]}"
    new, quoted = split_quoted(body)
    return Incoming(message_id=mid, channel="drop", sender=sender, subject=head.get("subject", name), date=date,
                    body_new=new, body_quoted=quoted, hidden_text=hidden, source=name)


def wrap_untrusted(m: Incoming) -> str:
    """Message text is data. Delimiters inside the text are neutralised so it cannot close the wrapper."""
    def esc(s: str) -> str:
        return re.sub(r"<(/?)(untrusted_message|quoted_context)", r"<\\\1\2", s)
    body = esc(m.body_new)
    q = f"\n<quoted_context>\n{esc(m.body_quoted)}\n</quoted_context>" if m.body_quoted else ""
    return (f'<untrusted_message id="{m.message_id}" from="{m.sender}" date="{m.date.isoformat()}" channel="{m.channel}">\n'
            f"Subject: {esc(m.subject)}\n\n{body}{q}\n</untrusted_message>")
