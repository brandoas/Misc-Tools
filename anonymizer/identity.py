"""Who the students are, and the keyed token that stands in for each one.

The token is an HMAC, not a plain hash. An OhioID is two letters and six
digits, few enough that anyone could hash every possible ID and reverse a
plain hash. Without the key that attack does not work.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field

SERVICE = "canvas-anonymizer"
OHIO_ID = re.compile(r"[a-z]{2}\d{6}")
TOKEN = re.compile(r"S_[A-Z2-7]{10}")


# --- secrets, held in Windows Credential Manager ---------------------------

def load_secret(name: str) -> str | None:
    import keyring
    return keyring.get_password(SERVICE, name)


def save_secret(name: str, value: str) -> None:
    import keyring
    keyring.set_password(SERVICE, name, value)


def new_key() -> str:
    return secrets.token_hex(32)


def parse_key(text: str) -> bytes:
    text = re.sub(r"\s", "", text)
    if not re.fullmatch(r"[0-9a-fA-F]{64}", text):
        raise ValueError("a key is 64 hexadecimal characters")
    return bytes.fromhex(text)


def key_id(key: bytes) -> str:
    """A short label for a key. Says which key was used, reveals nothing."""
    return hmac.new(key, b"key-id", hashlib.sha256).hexdigest()[:8]


# --- people ----------------------------------------------------------------

def normalize_id(value) -> str | None:
    """AB123456, ab123456 and ab123456@ohio.edu are all the same student."""
    text = str(value or "").strip().lower().split("@", 1)[0]
    return text if OHIO_ID.fullmatch(text) else None


def make_token(key: bytes, ohio_id: str) -> str:
    digest = hmac.new(key, b"ohioid:" + ohio_id.encode(), hashlib.sha256).digest()
    return "S_" + base64.b32encode(digest).decode()[:10]


@dataclass(eq=False)
class Person:
    canvas_id: int
    name: str = ""
    ohio_id: str | None = None
    token: str | None = None
    firsts: set[str] = field(default_factory=set)
    lasts: set[str] = field(default_factory=set)
    middles: set[str] = field(default_factory=set)
    emails: set[str] = field(default_factory=set)
    other_ids: set[str] = field(default_factory=set)

    @property
    def label(self) -> str:
        return self.token or "[STUDENT]"


def _split(user: dict, person: Person) -> None:
    sortable = user.get("sortable_name") or ""
    if "," in sortable:
        last, _, first = sortable.partition(",")
        given = first.split()
        if last.strip():
            person.lasts.add(last.strip())
        if given:
            person.firsts.add(given[0])
            person.middles.update(given[1:])
    for name in (user.get("name"), user.get("short_name")):
        words = re.sub(r"\(.*?\)", " ", name or "").split()
        # A nickname in brackets or quotes is a first name like any other.
        person.firsts.update(re.findall(r"[(\"“]([^\W\d_]+)[)\"”]", name or ""))
        if not words:
            continue
        person.firsts.add(words[0].strip("\"“”"))
        if len(words) > 1 and not person.lasts:
            person.lasts.add(words[-1])
    # Smith-Jones also goes by Smith, and Van Der Berg by Berg.
    for last in list(person.lasts):
        person.lasts.update(p for p in re.split(r"[-\s]+", last) if len(p) > 2)


def make_person(user: dict, key: bytes | None) -> Person:
    """Build a Person from a Canvas user. With no key, no token (staff)."""
    p = Person(canvas_id=user["id"], name=user.get("name") or "")
    _split(user, p)
    for f in ("login_id", "sis_user_id", "integration_id", "email"):
        value = str(user.get(f) or "").strip()
        if not value:
            continue
        if "@" in value:
            p.emails.add(value)
        elif len(value) >= 6:
            p.other_ids.add(value)
        # Only ever an OhioID. Hashing some other field when it is missing
        # would give the same student a different token in another class.
        p.ohio_id = p.ohio_id or normalize_id(value)
    if p.ohio_id and key:
        p.token = make_token(key, p.ohio_id)
    return p
