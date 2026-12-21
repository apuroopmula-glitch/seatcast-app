"""Email for Seatcast: address checks, the messages, and sending them over SMTP.

Environment (secrets: never commit, log or print them)
  SEATCAST_SMTP_USER      the sending account; email stays off unless this and the password are set
  SEATCAST_SMTP_PASSWORD  its password (for Gmail, an app password typed without spaces)
  SEATCAST_SMTP_HOST      default smtp.gmail.com
  SEATCAST_SMTP_PORT      default 587 (STARTTLS)
  SEATCAST_EMAIL_FROM     the From address, default SEATCAST_SMTP_USER
  SEATCAST_SITE_URL       the website's address, used in stop links
"""

import logging
import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

log = logging.getLogger("seatcast")

TIMEOUT = 10  # seconds, for each step of talking to the mail server
BATCH_SECONDS = 60  # of sending, for one Mailer: the scraper has other subjects to check
FOOTER = "Not affiliated with or endorsed by Virginia Tech."

_LOCAL = r"[a-z0-9_%+'-]+(?:\.[a-z0-9_%+'-]+)*"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ADDRESS = re.compile(rf"{_LOCAL}@(?:{_LABEL}\.)+[a-z]{{2,63}}")


def configured() -> bool:
    return bool(os.environ.get("SEATCAST_SMTP_USER") and os.environ.get("SEATCAST_SMTP_PASSWORD"))


def site_url() -> str:
    return (os.environ.get("SEATCAST_SITE_URL") or "https://seatcast.net").rstrip("/")


def valid(text):
    """The address in lower case, or None if it isn't a plain one."""
    if not isinstance(text, str):
        return None
    text = text.strip().lower()
    if len(text) > 254 or len(text.partition("@")[0]) > 64 or not _ADDRESS.fullmatch(text):
        return None
    return text


def canonical(email: str) -> str:
    """One form for every spelling that reaches the same mailbox, for counting only: never send to it."""
    local, _, domain = email.partition("@")
    local = local.partition("+")[0] or local
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


def _message(to: str, subject: str, text: str) -> EmailMessage:
    sender = os.environ.get("SEATCAST_EMAIL_FROM") or os.environ.get("SEATCAST_SMTP_USER") or ""
    m = EmailMessage()
    m["From"] = formataddr(("Seatcast", sender))
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = formatdate()
    m["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or "seatcast.invalid")
    m["Auto-Submitted"] = "auto-generated"
    m.set_content(text)
    return m


def code_message(to: str, code: str) -> EmailMessage:
    return _message(to, f"{code} is your Seatcast code",
                    f"Your Seatcast code is {code}\n\n"
                    "Enter it on the Seatcast page to get seat alerts at this address. It works for 10 minutes.\n\n"
                    "Didn't ask for this? You can ignore it, and you won't get any alerts.\n\n"
                    f"{FOOTER}\n")


def test_message(to: str) -> EmailMessage:
    return _message(to, "Seatcast test", f"Seatcast can send email to this address.\n\n{FOOTER}\n")


def alert_message(to: str, payload: dict, crn: str, stop_token: str) -> EmailMessage:
    """The email for one opening, from the same payload a push notification carries."""
    site = site_url()
    m = _message(to, f"{payload['title']} (CRN {crn})",
                 f"{payload['body']}\n\n"
                 f"Open HokieSPA: {payload['url']}\n\n"
                 f"Stop these emails: {site}/stop?t={stop_token}&crn={crn}\n\n"
                 f"{FOOTER}\n")
    m["List-Unsubscribe"] = f"<{site}/api/email/stop?t={stop_token}>"
    m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    return m


def _account_level(e) -> bool:
    """Whether the next message would fail too: a timeout, a closing server, or a refused sender or account."""
    if isinstance(e, TimeoutError) or isinstance(e.__context__, TimeoutError):  # smtplib wraps read timeouts
        return True
    if isinstance(e, (smtplib.SMTPServerDisconnected, smtplib.SMTPSenderRefused, smtplib.SMTPAuthenticationError)):
        return True
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        code, words = next(iter(e.recipients.values()), (0, b""))
    else:
        code, words = getattr(e, "smtp_code", None), getattr(e, "smtp_error", b"")
    return code == 421 or b"5.4.5" in (words if isinstance(words, bytes) else str(words).encode())  # 5.4.5: over quota


class Mailer:
    """One connection to the mail server, opened on the first send and kept for a batch.

    send() never raises. After an account-level error, or BATCH_SECONDS of sending, the rest just fail.
    `problem` holds what broke (type and code only, since a server's own words can hold an address) when
    it's the account or the server, not one student's address.
    """

    def __init__(self, smtp=smtplib.SMTP, clock=time.monotonic):
        self._make = smtp
        self._clock = clock
        self._spent = 0.0  # seconds inside send()
        self._smtp = None
        self._dead = False  # the account or server is broken: don't try again for every student in the batch
        self.problem = None

    def _connect(self):
        host = os.environ.get("SEATCAST_SMTP_HOST") or "smtp.gmail.com"
        port = int(os.environ.get("SEATCAST_SMTP_PORT") or 587)
        self._smtp = self._make(host, port, timeout=TIMEOUT)
        self._smtp.starttls(context=ssl.create_default_context())
        self._smtp.login(os.environ.get("SEATCAST_SMTP_USER", ""), os.environ.get("SEATCAST_SMTP_PASSWORD", ""))

    def _drop(self):
        if self._smtp is not None:
            try:
                self._smtp.close()
            except Exception:
                pass
            self._smtp = None

    def send(self, msg: EmailMessage) -> str:
        """Send one message: 'sent' or 'failed'."""
        if self._dead or self._spent >= BATCH_SECONDS:
            return "failed"
        started = self._clock()
        try:
            return self._send(msg)
        finally:
            self._spent += self._clock() - started

    def _send(self, msg: EmailMessage) -> str:
        for last_try in (False, True):
            reused = self._smtp is not None
            try:
                if not reused:
                    self._connect()
            except Exception as e:
                self._drop()
                self._dead = True
                return self._failed(e)
            try:
                self._smtp.send_message(msg)
                return "sent"
            except smtplib.SMTPServerDisconnected as e:  # nothing was accepted: once more on a new connection
                self._drop()
                if last_try or isinstance(e.__context__, TimeoutError):
                    self._dead = True
                    return self._failed(e)
            except smtplib.SMTPRecipientsRefused as e:
                self._dead = _account_level(e)
                code, _ = next(iter(e.recipients.values()), (0, b""))
                return self._failed(e, code, blame_account=self._dead)
            except Exception as e:
                self._drop()
                self._dead = _account_level(e)
                return self._failed(e)
        return "failed"

    def _failed(self, e, code=None, blame_account=True) -> str:
        code = code or getattr(e, "smtp_code", None)
        what = type(e).__name__ + (f" ({code})" if code else "")
        log.warning("email failed: %s", what)
        if blame_account:
            self.problem = what
        return "failed"

    def close(self) -> None:
        if self._smtp is not None:
            try:
                self._smtp.quit()
            except Exception:
                self._drop()
            self._smtp = None
