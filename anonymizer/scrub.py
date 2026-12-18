"""Find student identifiers in text and replace them.

A Matcher is built for the owner, or owners, of one submission. Their own
names are replaced even when a first or last name stands alone. A classmate is
replaced only on a full name, ID or email. A classmate's lone name is reported
instead, because it may be an ordinary word or somebody else entirely.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple

from .identity import TOKEN, Person

#: Names that are also ordinary or technical words. Matched only when
#: capitalized, and never enough on their own to hold a file back.
AMBIGUOUS = set("""
able abel art ash august autumn banks bash bell berry best bill black block
blue bond booth bridge brook brooks brown bush carter case chance chase church
clay close cloud cole cook cross day dean drew early east english faith field
fields fish flowers ford forest fox france frank frost gates gene grace grant
gray green guy hall hand harbor hardy heath hill holly hope house hunter iris
ivy jack jade jean jordan joy june justice king lake lane large law link little
long lord love major man mark marsh martin mason may miles mills moon moore
north olive page paige park parker parks parrish path pierce piper plane point
pool pope porter post power powers price prince ray reed rich ring rivers rob
robin rock root rose rush ruby sage sandy sharp short skip small snow sky south
star stone string strong summer swift table temple terry trace tucker victor
violet wall walls ward waters way weaver web webb west white will wise wood
woods worth wright young
""".split())

#: Names that are too common as words to replace at all. Reported, not changed.
STOP = set("a an as at be by do go he ho in is it me my no of on or so the to up us we".split())

L = r"[^\W\d_]"                       # any letter, accents included
#: In code and JSON, "\\nSmith" is an escape and then a name, not "nSmith".
NOT_AFTER = rf"(?:(?<!{L})|(?<=\\[nrt]))"
NOT_BEFORE = rf"(?!{L})"
#: Allows a following capital, so JohnLab3 still matches John.
CAMEL_END = r"(?-i:(?![a-zà-ÿ]))"

GENERIC = [
    ("[EMAIL]", re.compile(
        r"(?<![\w.+-])(?!git@)[\w.+-]+@(?!(?:[\w-]+\.)*(?:example\.\w+|\w+\.(?:local|test|lan|example|invalid))\b)"
        r"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}", re.I)),
    ("[SSN]", re.compile(r"(?<![\w.-])\d{3}-\d{2}-\d{4}(?![\w-])")),
    ("[PHONE]", re.compile(
        r"(?<![\w.(-])(?:\+?1[ .-]?)?(?:\(\d{3}\) ?\d{3}[ .-]\d{4}|\d{3}([.-])\d{3}\1\d{4})(?![\w-]|\.\d)")),
    ("[OHIOID]", re.compile(r"(?<![A-Za-z0-9])[a-z]{2}\d{6}(?![A-Za-z0-9])", re.I)),
    ("[PID]", re.compile(r"(?<![A-Za-z0-9])P\d{8,9}(?![A-Za-z0-9])", re.I)),
]


class Hit(NamedTuple):
    start: int
    end: int
    replacement: str


def _plain(name: str) -> str:
    decomposed = unicodedata.normalize("NFD", name)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _spellings(name: str) -> set[str]:
    """José, Jose, and both apostrophes in O'Brien."""
    out = {name, _plain(name), unicodedata.normalize("NFC", name),
           unicodedata.normalize("NFD", name)}
    for v in list(out):
        if "'" in v or "’" in v:
            out |= {v.replace("’", "'"), v.replace("'", "’"),
                    v.replace("'", "").replace("’", "")}
    return {v for v in out if v}


def _any(names) -> str:
    spelled = {s for n in names for s in _spellings(n)}
    return "|".join(re.escape(s).replace(r"\ ", r"[\s_-]+")
                    for s in sorted(spelled, key=len, reverse=True))


def _full_name(p: Person) -> list[re.Pattern]:
    out = []
    middle = r"(?:(?-i:[A-Z])\.?"
    if p.middles:
        middle += "|" + _any(p.middles)
    middle += r")"
    sep = r"[\s.,_\-]{1,3}"
    for first in p.firsts:
        for last in p.lasts:
            if first.lower() == last.lower():
                continue
            f, l = _any([first]), _any([last])
            patterns = [rf"(?:{f}){sep}(?:{middle}{sep}){{0,2}}(?:{l})",
                        rf"(?:{l}){sep}(?:{f})"]
            # Run together, as in a username. Short pairs make real words.
            if len(first) + len(last) >= 7:
                patterns += [rf"(?:{f})(?:{l})", rf"(?:{l})(?:{f})"]
            handle = (first[0] + last).lower()
            if len(handle) >= 5 and handle not in AMBIGUOUS:
                patterns += [rf"{re.escape(_plain(first[0]))}(?:{l})",
                             rf"(?:{l}){re.escape(_plain(first[0]))}"]
            out.append(re.compile(
                NOT_AFTER + "(?:" + "|".join(patterns) + ")" + CAMEL_END, re.I))
    return out


def _ids(p: Person) -> list[re.Pattern]:
    out = [re.compile(rf"(?<=users/){p.canvas_id}(?!\d)")]
    if p.ohio_id:
        out.append(re.compile(rf"{p.ohio_id}(?:@(?:[\w-]+\.)*ohio\.edu)?(?!\d)", re.I))
    for value in p.emails | p.other_ids:
        out.append(re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])", re.I))
    return out


def _lone_own(name: str) -> re.Pattern | None:
    low = name.lower()
    if low in STOP or len(name) < 2:
        return None
    s = _any([name])
    if low in AMBIGUOUS or len(name) <= 3:
        forms = {name[:1].upper() + name[1:]}
        if len(name) > 2:
            forms.add(name.upper())
        # A lower case "will" is a word, except in a prompt or a home folder.
        return re.compile(
            rf"{NOT_AFTER}(?:{_any(forms)}){CAMEL_END}"
            rf"|{NOT_AFTER}(?i:{s})(?=@)"
            rf"|(?<=/home/)(?i:{s}){NOT_BEFORE}"
            rf"|(?<=\\Users\\)(?i:{s}){NOT_BEFORE}"
            rf"|(?<=/Users/)(?i:{s}){NOT_BEFORE}")
    return re.compile(NOT_AFTER + f"(?:{s})" + CAMEL_END, re.I)


def _lone_other(name: str) -> re.Pattern | None:
    if len(name) < 2:
        return None
    return re.compile(
        NOT_AFTER + f"(?:{_any([name[:1].upper() + name[1:]])})" + NOT_BEFORE)


class Roster:
    """Everyone in the class, with the patterns compiled once."""

    def __init__(self, students: list[Person], staff: list[Person] = ()):
        self.students = students
        self.strong = [(rx, p) for p in students for rx in _full_name(p) + _ids(p)]
        self.staff = [rx for p in staff for rx in _full_name(p)]

    def matcher(self, owners: list[Person]) -> "Matcher":
        return Matcher(self, owners)


class Matcher:
    def __init__(self, roster: Roster, owners: list[Person]):
        self.roster = roster
        own: dict[str, set[str]] = {}
        for p in owners:
            for n in p.firsts | p.lasts | {m for m in p.middles if len(m) > 2}:
                own.setdefault(n.lower(), set()).add(p.label)
        # Two group members both called Sam: no way to say which was meant.
        self.own = [(rx, labels.pop() if len(labels) == 1 else "[STUDENT]")
                    for n, labels in own.items() if (rx := _lone_own(n_title(n)))]
        self.own_long = [n for n in own if len(n) >= 6 and n not in AMBIGUOUS]
        self.lone = []
        for p in roster.students:
            if p in owners:
                continue
            for n in p.firsts | p.lasts:
                if n.lower() not in own and (rx := _lone_other(n)):
                    weak = n.lower() in AMBIGUOUS or n.lower() in STOP
                    self.lone.append((rx, p.label, weak))
        for n in own:
            if n in STOP and (rx := _lone_other(n)):
                self.lone.append((rx, "the author", True))
        self.find = lru_cache(maxsize=200_000)(self._find)

    def _staff_spans(self, text: str) -> list[tuple[int, int]]:
        return [m.span() for rx in self.roster.staff for m in rx.finditer(text)]

    def _find(self, text: str, strong_only: bool = False) -> tuple[Hit, ...]:
        """Every identifier in the text, as non-overlapping spans in order."""
        raw = []   # (start, end, replacement, is a known person)
        for rx, p in self.roster.strong:
            raw += [(*m.span(), p.label, True) for m in rx.finditer(text)]
        if not strong_only:
            staff = None
            for rx, label in self.own:
                for m in rx.finditer(text):
                    if staff is None:
                        staff = self._staff_spans(text)
                    if not any(s < m.end() and m.start() < e for s, e in staff):
                        raw.append((*m.span(), label, True))
        for label, rx in GENERIC:
            raw += [(*m.span(), label, False) for m in rx.finditer(text)]
        if not raw:
            return ()

        raw.sort(key=lambda r: (r[0], -r[1]))
        hits, cluster = [], [raw[0]]
        for r in raw[1:] + [None]:
            if r and r[0] < max(c[1] for c in cluster):
                cluster.append(r)
                continue
            # A known person beats a generic label, then the longest match.
            best = max(cluster, key=lambda c: (c[3], c[1] - c[0]))
            hits.append(Hit(cluster[0][0], max(c[1] for c in cluster), best[2]))
            cluster = [r]
        return tuple(hits)

    def scrub(self, text: str, strong_only: bool = False) -> str:
        if not text:
            return text
        for h in reversed(self.find(text, strong_only)):
            text = text[:h.start] + h.replacement + text[h.end:]
        return text

    def leaks(self, text: str, strong_only: bool = False) -> bool:
        """Is anything still identifiable in text that was already scrubbed?"""
        text = TOKEN.sub("|", text)
        if self.find(text, strong_only):
            return True
        if strong_only:
            return False
        for s, e in reversed(sorted(self._staff_spans(text))):
            text = text[:s] + "|" + text[e:]
        low = text.lower()
        return any(n in low for n in self.own_long)

    def mentions(self, text: str) -> tuple[set[str], set[str]]:
        """Classmates whose lone first or last name appears: (clear, weak)."""
        text = TOKEN.sub("|", text)
        staff = self._staff_spans(text)
        clear, weak = set(), set()
        for rx, label, is_weak in self.lone:
            for m in rx.finditer(text):
                if not any(s < m.end() and m.start() < e for s, e in staff):
                    (weak if is_weak else clear).add(label)
                    break
        return clear, weak


def n_title(name: str) -> str:
    return name[:1].upper() + name[1:]
