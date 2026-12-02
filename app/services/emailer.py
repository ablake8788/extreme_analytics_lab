"""
emailer.py - send generated reports and files by email (SMTP).

Settings (config.ini -> config.local.ini -> environment, later wins):

  [email]
  enabled            = true
  smtp_server        = mail.yourcompany.com
  smtp_port          = 587
  security           = starttls          ; starttls (port 587) | ssl (port 465) | none
  smtp_user          = reports@yourcompany.com
  smtp_password      =                   ; config.local.ini ONLY (or APP_SMTP_PASSWORD)
  from_email         = reports@yourcompany.com
  from_name          = Titanium Analytics
  to_email           = Alex Blake <alex@yourcompany.com>, ops@yourcompany.com   (commas or new lines)
  cc_email           = manager@yourcompany.com          ; optional - copied (CC) by default
  allow_typed_recipients = false     ; true: other addresses can be typed in the Email dialog
  allowed_domains    =               ; optional, with the above: only these domains can be typed
  subject_prefix     = [Titanium Analytics]
  max_attachment_mb  = 20

  The same keys are also accepted under their longer names (smtp_host, username,
  password, from_address, recipients), and in a section called [smtp].
  security: when not set, port 465 uses ssl, any other port starttls.

  Environment variables: APP_SMTP_HOST, APP_SMTP_PORT, APP_SMTP_USER,
  APP_SMTP_PASSWORD, APP_EMAIL_FROM, APP_EMAIL_RECIPIENTS, APP_EMAIL_CC.

Files are only ever sent (To or CC) to addresses in to_email or cc_email, so the app
cannot be used to mail anyone else - unless allow_typed_recipients = true, which lets
people type other addresses in the dialog (limited to allowed_domains when that is set,
at most 10 per email, every one written to the log). In the Email dialog every address
can be put on To, on CC or left out; cc_email addresses start on CC. The password is never returned to the browser. Each send
is written to logs/email.log (time, file, recipients, result - no file content).
"""
from __future__ import annotations

import mimetypes
import re
import smtplib
import ssl
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid
from pathlib import Path

from app.server_settings import ROOT, _read_ini, get_setting, is_frozen

_ADDR = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


class EmailError(Exception):
    """A message for the person using the app (no passwords, no server internals)."""


@dataclass
class Recipient:
    name: str
    address: str

    def label(self) -> str:
        return f"{self.name} <{self.address}>" if self.name else self.address


@dataclass
class EmailSettings:
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    security: str = "starttls"
    username: str = ""
    password: str = ""
    from_address: str = ""
    from_name: str = "Titanium Analytics"
    recipients: list = field(default_factory=list)
    cc: list = field(default_factory=list)            # cc_email - on CC by default, also allowed on To
    allow_typed: bool = False                         # other addresses may be typed in the dialog
    allowed_domains: list = field(default_factory=list)   # limits typed addresses, when not empty
    max_typed: int = 10
    subject_prefix: str = "[Titanium Analytics]"
    max_attachment_mb: float = 20.0
    timeout: float = 30.0

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.smtp_host and self.from_address and self.recipients)

    def problem(self) -> str:
        if not self.enabled:
            return "Email is switched off - set [email] enabled = true in config.ini or config.local.ini."
        missing = [k for k, v in (("smtp_host", self.smtp_host), ("from_address", self.from_address)) if not v]
        if missing:
            return "Email is not set up - add " + ", ".join({"smtp_host": "smtp_server", "from_address": "from_email"}[m] for m in missing) + " to [email] in config.local.ini."
        if not self.recipients:
            return "No recipients - add [email] to_email = address, address, ... to config.local.ini."
        return ""

    def allowed(self) -> list:
        """Everyone who may receive a file: to_email, then cc_email addresses not already in it."""
        seen = {r.address.lower() for r in self.recipients}
        return list(self.recipients) + [r for r in self.cc if r.address.lower() not in seen]

    def public_status(self) -> dict:
        ccs = {r.address.lower() for r in self.cc}
        return {"configured": self.configured, "problem": self.problem(),
                "from": formataddr((self.from_name, self.from_address)) if self.from_address else "",
                "recipients": [{"name": r.name, "address": r.address, "default": "cc" if r.address.lower() in ccs else "to"}
                               for r in self.allowed()],
                "max_attachment_mb": self.max_attachment_mb,
                "allow_typed": self.allow_typed, "allowed_domains": list(self.allowed_domains)}

    def typed_ok(self, address: str) -> str:
        """'' when a typed address may be used, otherwise why not."""
        if not self.allow_typed:
            return "Not on the recipients list in the settings"
        if not _ADDR.match(address):
            return "Not a valid email address"
        if self.allowed_domains and address.rsplit("@", 1)[-1].lower() not in self.allowed_domains:
            return "Only addresses at " + ", ".join(self.allowed_domains) + " can be typed"
        return ""


def parse_recipients(text: str) -> list[Recipient]:
    """'Alex <a@x.com>, b@y.com; c@z.com' (commas, semicolons or new lines) -> recipients,
    invalid or repeated addresses left out."""
    if not text:
        return []
    out, seen = [], set()
    for name, addr in getaddresses([text.replace(";", ",").replace("\n", ",")]):
        addr = addr.strip()
        if _ADDR.match(addr) and addr.lower() not in seen:
            seen.add(addr.lower())
            out.append(Recipient(name.strip(), addr))
    return out


ALIASES = {  # key -> other names accepted for it
    "smtp_host": ("smtp_server",), "username": ("smtp_user",), "password": ("smtp_password",),
    "from_address": ("from_email",), "recipients": ("to_email",), "cc": ("cc_email", "cc_recipients"),
}


def load_email_settings() -> EmailSettings:
    ini = _read_ini()
    section = "email" if ini.has_section("email") or not ini.has_section("smtp") else "smtp"

    def get(env, key, default=None):
        for name in (key,) + ALIASES.get(key, ()):
            v = get_setting(env, section, name, None, ini)
            if v is not None:
                return v
        return default

    def num(env, key, default, cast=float):
        try:
            return cast(get(env, key, default))
        except (TypeError, ValueError):
            return default

    port = num("APP_SMTP_PORT", "smtp_port", 587, int)
    sec = str(get(None, "security", "ssl" if port == 465 else "starttls")).strip().lower()
    return EmailSettings(
        enabled=str(get("APP_EMAIL_ENABLED", "enabled", "false")).strip().lower() in ("1", "true", "yes", "on"),
        smtp_host=str(get("APP_SMTP_HOST", "smtp_host", "")).strip(),
        smtp_port=port,
        security=sec if sec in ("starttls", "ssl", "none") else "starttls",
        username=str(get("APP_SMTP_USER", "username", "")).strip(),
        password=str(get("APP_SMTP_PASSWORD", "password", "")),
        from_address=str(get("APP_EMAIL_FROM", "from_address", "")).strip(),
        from_name=str(get(None, "from_name", "Titanium Analytics")).strip(),
        recipients=parse_recipients(str(get("APP_EMAIL_RECIPIENTS", "recipients", ""))),
        cc=parse_recipients(str(get("APP_EMAIL_CC", "cc", ""))),
        subject_prefix=str(get(None, "subject_prefix", "[Titanium Analytics]")).strip(),
        max_attachment_mb=num(None, "max_attachment_mb", 20.0),
        allow_typed=str(get("APP_EMAIL_ALLOW_TYPED", "allow_typed_recipients", "false")).strip().lower() in ("1", "true", "yes", "on"),
        allowed_domains=[d.strip().lower().lstrip("@") for d in re.split(r"[,\s]+", str(get(None, "allowed_domains", ""))) if d.strip()],
        timeout=num(None, "timeout_seconds", 30.0),
    )


def pick(settings: EmailSettings, wanted, required: bool = True) -> list[Recipient]:
    """The chosen recipients - addresses in to_email / cc_email, or typed ones when allowed."""
    allowed = {r.address.lower(): r for r in settings.allowed()}
    out, bad, seen = [], [], set()
    for w in wanted or []:
        addr = str(w).strip()
        key = addr.lower()
        if key in seen:
            continue
        r = allowed.get(key)
        if r is None:
            why = settings.typed_ok(addr)
            if why:
                bad.append((why, addr))
                continue
            r = Recipient("", addr)
        seen.add(key)
        out.append(r)
    if bad:
        raise EmailError(bad[0][0] + ": " + ", ".join(a for w, a in bad if w == bad[0][0]))
    if required and not out:
        raise EmailError("Choose at least one recipient.")
    return out


def pick_to_cc(settings: EmailSettings, to_wanted, cc_wanted) -> tuple[list[Recipient], list[Recipient]]:
    """To and CC lists, both checked against the settings; an address on To is not repeated on CC."""
    to = pick(settings, to_wanted)
    on_to = {r.address.lower() for r in to}
    cc = [r for r in pick(settings, cc_wanted, required=False) if r.address.lower() not in on_to]
    listed = {r.address.lower() for r in settings.allowed()}
    if sum(r.address.lower() not in listed for r in to + cc) > settings.max_typed:
        raise EmailError(f"At most {settings.max_typed} typed addresses per email.")
    return to, cc


def _log(line: str) -> None:
    try:
        base = Path.cwd() if is_frozen() else ROOT
        d = base / "logs"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "email.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def send(settings: EmailSettings, to: list[Recipient], subject: str, body: str,
         attachments: list[tuple[str, bytes]], smtp_factory=None, cc: list[Recipient] | None = None) -> str:
    """Send one message with the attachments; returns its Message-ID. Raises EmailError."""
    if not settings.configured:
        raise EmailError(settings.problem() or "Email is not set up.")
    total = sum(len(b) for _, b in attachments)
    if total > settings.max_attachment_mb * 1024 * 1024:
        raise EmailError(f"The file is {total / 1048576:.1f} MB - more than the {settings.max_attachment_mb:g} MB email limit. "
                         "Download it and share it another way.")
    msg = EmailMessage()
    msg["Subject"] = f"{settings.subject_prefix} {subject}".strip()
    msg["From"] = formataddr((settings.from_name, settings.from_address))
    msg["To"] = ", ".join(formataddr((r.name, r.address)) for r in to)
    if cc:
        msg["Cc"] = ", ".join(formataddr((r.name, r.address)) for r in cc)   # send_message delivers to To + Cc
    msg["Message-ID"] = make_msgid(domain=settings.from_address.split("@")[-1] or None)
    msg["Date"] = formatdate(localtime=True)          # required by the mail standard; strict providers (Outlook.com) junk mail without it
    msg.set_content(body)
    for name, data in attachments:
        ctype, _ = mimetypes.guess_type(name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)

    names = ", ".join(n for n, _ in attachments)
    who = ", ".join(r.address for r in to) + (" cc " + ", ".join(r.address for r in cc) if cc else "")
    factory = smtp_factory or (smtplib.SMTP_SSL if settings.security == "ssl" else smtplib.SMTP)
    try:
        kw = {"timeout": settings.timeout}
        if settings.security == "ssl" and smtp_factory is None:
            kw["context"] = ssl.create_default_context()
        with factory(settings.smtp_host, settings.smtp_port, **kw) as s:
            if settings.security == "starttls":
                s.starttls(context=ssl.create_default_context())
            if settings.username:
                s.login(settings.username, settings.password)
            s.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        _log(f"FAILED {names} -> {who}: sign-in refused")
        raise EmailError("The mail server refused the sign-in - check [email] smtp_user and smtp_password in config.local.ini.") from None
    except smtplib.SMTPRecipientsRefused:
        _log(f"FAILED {names} -> {who}: recipients refused")
        raise EmailError("The mail server refused the recipients.") from None
    except (smtplib.SMTPException, OSError) as exc:
        _log(f"FAILED {names} -> {who}: {exc.__class__.__name__}")
        raise EmailError(f"Could not send the email ({exc.__class__.__name__}) - check [email] smtp_server, smtp_port and "
                         "security, and that this computer can reach the mail server.") from None
    _log(f"SENT {names} ({total:,} bytes) -> {who}")
    return msg["Message-ID"]


def default_body(filename: str, note: str = "", sender_label: str = "") -> str:
    lines = [f"Attached: {filename}", ""]
    if note.strip():
        lines += [note.strip(), ""]
    lines += [f"Sent from Titanium Analytics{(' by ' + sender_label) if sender_label else ''} on {time.strftime('%Y-%m-%d %H:%M')}."]
    return "\n".join(lines)
