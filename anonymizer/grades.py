"""Build grade.json: one student's score, rubric results and comments.

Only free text about the student is scrubbed and checked. The rubric's own
wording is left alone, so a criterion called "Page layout" survives a student
whose last name is Page.
"""

from __future__ import annotations

import json

from .process import Result, inspect


def has_feedback(sub: dict) -> bool:
    return bool(sub.get("score") is not None or sub.get("excused")
                or sub.get("rubric_assessment") or sub.get("submission_comments"))


def _rubric(assignment: dict, sub: dict, clean) -> list[dict]:
    assessed = dict(sub.get("rubric_assessment") or {})
    rows = []
    for c in assignment.get("rubric") or []:
        mark = assessed.pop(c["id"], None) or {}
        ratings = {r.get("id"): r for r in c.get("ratings") or []}
        rating = ratings.get(mark.get("rating_id")) or {}
        rows.append({
            "criterion": c.get("description"),
            "details": c.get("long_description") or None,
            "points": mark.get("points"),
            "points_possible": c.get("points"),
            "rating": rating.get("description"),
            "rating_details": rating.get("long_description") or None,
            "comment": clean(mark.get("comments")),
        })
    # Marks left from before the rubric was edited still count as feedback.
    for mark in assessed.values():
        rows.append({
            "criterion": None, "details": "no longer in the rubric",
            "points": mark.get("points"), "points_possible": None,
            "rating": None, "rating_details": None,
            "comment": clean(mark.get("comments"))})
    return rows


def _author(comment: dict, people: dict, staff: set[int]) -> str:
    who = comment.get("author_id") or (comment.get("author") or {}).get("id")
    # Staff first: a TA may also be listed as a student in the class.
    if who in staff:
        return "Instructor"
    return people[who].label if who in people else "Unknown"


def build(assignment: dict, title: str, sub: dict, person, people: dict,
          staff: set[int], matcher) -> Result:
    free_text: list[str] = []

    def clean(text):
        if not text:
            return None
        free_text.append(matcher.scrub(text))
        return free_text[-1]

    grade = {
        "student": person.label,
        "assignment": title,
        "assignment_id": assignment["id"],
        "score": sub.get("score"),
        "points_possible": assignment.get("points_possible"),
        "grade": sub.get("grade"),
        "points_deducted_late": sub.get("points_deducted"),
        "attempt": sub.get("attempt"),
        "submitted_at": sub.get("submitted_at"),
        "graded_at": sub.get("graded_at"),
        "late": bool(sub.get("late")),
        "missing": bool(sub.get("missing")),
        "excused": bool(sub.get("excused")),
        # The grade is for an older attempt than the files beside it.
        "resubmitted_since_grading": sub.get("grade_matches_current_submission") is False,
        "rubric": _rubric(assignment, sub, clean),
        "comments": [{
            "author": _author(c, people, staff),
            "created_at": c.get("created_at"),
            "attempt": c.get("attempt"),
            "text": clean(c.get("comment")),
            "attachments_not_downloaded": len(c.get("attachments") or [])
            + bool(c.get("media_comment")),
        } for c in sub.get("submission_comments") or []],
    }
    result = Result(True, ".json",
                    json.dumps(grade, indent=2, ensure_ascii=False).encode("utf-8"))
    return inspect(result, free_text, [], matcher)
