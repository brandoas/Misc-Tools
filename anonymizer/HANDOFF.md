# Handoff: anonymizer

Paste this into a new Claude Code session opened at the root of this repo.

> This repo is public. Keep student data, tokens, keys, server names and
> anything about academic integrity checks out of it, including this file.

## Where things stand (2026-12-17)

`anonymizer/` downloads Canvas file submissions, grades, rubric results and
comments, and replaces each student's identity with a keyed token. Read
`anonymizer/README.md` first for setup, use and limits.

- Built and tested on a home PC with invented students only. Word and Excel
  reopened scrubbed files correctly, and a PDF exported by Word came out clean.
- **It has never run against the real Canvas.** There was no token on that PC.
- No secret key has been created anywhere yet.

## Do next

1. Install `anonymizer/requirements.txt`, then run `python -m pytest anonymizer/tests`.
2. Make sure `.env` in the repo root has `ACCESS_TOKEN` (see `.env.example`).
   An existing `.env` from the other Canvas scripts works as it is.
3. Run `python -m anonymizer check`. It prints counts, never student values.
   Confirm that "OhioID found" covers nearly the whole class. If it does not,
   look at which Canvas field holds the ID and adjust `identity.py`.
4. Brandon runs `python -m anonymizer` on one small graded assignment. This
   creates the secret key. Back it up to a password manager straight away with
   `python -m anonymizer key`, and import that same key on any other PC.
5. Brandon compares a few `grade.json` files with SpeedGrader, and reads several
   released files and everything in `needs-review`.

## Rules for Claude

- Do not open `PRIVATE-do-not-share/`, and do not print the Canvas token, the
  key, or any student's data. Work from `report.csv` and counts.
- Brandon runs any command that shows the key or downloads real submissions,
  unless he asks otherwise in that session.
- Test with invented students only.

## Decisions already made

- Internal use, so the token is an HMAC-SHA256 of the OhioID. Outside research
  would need random codes and a check with the registrar or IRB.
- The student to token mapping is saved, in the private folder.
- Latest attempt only, and file upload assignments only.
- Every image is replaced with a gray box. No OCR.
- A student with no OhioID is held. Never hash some other field instead, because
  the same student would then get a different token elsewhere.
- Anything that cannot be checked is held, never passed through.
- The output folder is prompted for. Git folders are refused, and synced folders
  need confirmation.

## Not proven yet

- Real field formats. An OhioID is assumed to be two letters and six digits, and
  a PID to be P and eight or nine digits.
- Group assignments. Members are matched by shared file ID or group ID, which has
  been tested only with made-up Canvas responses.
- How many files a classmate's lone first name will hold. If it is too many,
  tune `Matcher.mentions` and the `AMBIGUOUS` list in `scrub.py`.
- PowerPoint output was checked with python-pptx, not in PowerPoint itself.

## Code map

`__main__.py` prompts and run, `canvas.py` API reads, `identity.py` key and
tokens, `scrub.py` matching, `process.py` one file plus the second check,
`office.py` and `pdf.py` formats, `grades.py` grade.json, `store.py` output.
