"""Read courses, assignments, people and files from Canvas. GET requests only."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .identity import load_secret

MAX_FILE = 250 * 1024 * 1024
ALL_STATES = ["active", "invited", "completed", "inactive", "rejected"]


class _Adapter(HTTPAdapter):
    """Retry brief failures, and never wait on Canvas forever."""

    def __init__(self):
        super().__init__(max_retries=Retry(
            total=5, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET"]))

    def send(self, request, **kw):
        kw["timeout"] = kw.get("timeout") or 120
        return super().send(request, **kw)


def _parse(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None


def order_terms(courses: list[dict], now: datetime | None = None) -> list[tuple[str, list[dict]]]:
    """Group courses by term, with the current semester first.

    Between semesters no term is in session, so the one that started most
    recently counts as current.
    """
    now = now or datetime.now(timezone.utc)
    terms: dict = {}
    for c in courses:
        t = c.get("term") or {}
        entry = terms.setdefault(t.get("id"), {
            "name": t.get("name") or "No term", "courses": [],
            "start": _parse(t.get("start_at")), "end": _parse(t.get("end_at"))})
        entry["courses"].append(c)

    dated = sorted((t for t in terms.values() if t["start"]),
                   key=lambda t: t["start"], reverse=True)
    undated = [t for t in terms.values() if not t["start"]]
    started = [t for t in dated if t["start"] <= now]
    in_session = [t for t in started if t["end"] and t["end"] >= now]
    current = (in_session or started)[:1]
    rest = [t for t in dated if t not in current]
    return [(t["name"] + ("  (current)" if t in current else ""),
             sorted(t["courses"], key=lambda c: c.get("name") or ""))
            for t in current + rest + undated]


class Canvas:
    def __init__(self):
        token = load_secret("canvas-token")
        if token:
            os.environ["CANVAS_API_TOKEN"] = token
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "course-admin"))
        import canvas_api     # exits with its own message if there is no token
        self.api = canvas_api
        self.api._session.mount("https://", _Adapter())

    def courses(self, every_state: bool = False) -> list[dict]:
        states = ["available"] + (["completed", "unpublished"] if every_state else [])
        found = self.api.get_paginated(
            "/api/v1/courses", {"include[]": "term", "state[]": states})
        return [c for c in found
                if any(e.get("type") in ("teacher", "ta") for e in c.get("enrollments", []))]

    def assignments(self, course: int) -> list[dict]:
        found = self.api.get_paginated(
            f"/api/v1/courses/{course}/assignments", {"order_by": "due_at"})
        return [a for a in found if "online_upload" in (a.get("submission_types") or [])]

    def people(self, course: int) -> tuple[list[dict], list[dict]]:
        """(students, staff). Students include dropped and concluded ones."""
        path = f"/api/v1/courses/{course}/users"
        students = self.api.get_paginated(path, {
            "enrollment_type[]": "student", "enrollment_state[]": ALL_STATES,
            "include[]": "email"})
        staff = self.api.get_paginated(path, {"enrollment_type[]": ["teacher", "ta"]})
        return students, staff

    def submissions(self, course: int, assignment: int) -> list[dict]:
        """Each student's latest attempt. Canvas returns only that by default."""
        return self.api.get_paginated(
            f"/api/v1/courses/{course}/assignments/{assignment}/submissions",
            {"include[]": ["user", "group", "rubric_assessment", "submission_comments"]})

    def download(self, attachment: dict) -> bytes:
        url = attachment["url"]
        # The token goes to Canvas only, never to a separate file host.
        same_host = urlsplit(url).netloc == urlsplit(self.api.BASE_URL).netloc
        get = self.api._session.get if same_host else requests.get
        r = get(url, timeout=120)
        r.raise_for_status()
        return r.content
