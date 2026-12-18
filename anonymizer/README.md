# anonymizer

Downloads file submissions, grades and comments from Canvas, and replaces each student's identity with
a token such as `S_K7Q2M9XR4T`. The same student gets the same token in every
assignment, class and semester. It only reads from Canvas.

## Setup

From the repo root:

```
pip install -r anonymizer/requirements.txt
copy .env.example .env
```

Put your Canvas token in `.env`, then run `python -m anonymizer check`. It shows
which student fields your account can see, without showing any student's data.

## Use

```
python -m anonymizer                  choose a class, assignments and folder
python -m anonymizer --all-courses    also list concluded and unpublished classes
python -m anonymizer key              show the secret key, to back it up
python -m anonymizer key import       enter the key on a second machine
```

The first run creates a secret key in Windows Credential Manager. **Back it up.**
Without it, new tokens will not match old ones. Anyone who has both the key and
a list of OhioIDs can identify students.

## Output

```
<folder you choose>/
    released/<course>/<assignment>/S_XXXXXXXXXX/01.docx
    released/<course>/<assignment>/S_XXXXXXXXXX/grade.json
    released/<course>/<assignment>/report.csv
    PRIVATE-do-not-share/mapping.csv
    PRIVATE-do-not-share/needs-review/...
```

Use `released`. Never share `PRIVATE-do-not-share`: the mapping names every
student, and the held files may too. In `needs-review`, `-ORIGINAL` files are
untouched and `-SCRUBBED` files are cleaned but doubtful. `report.csv` says why.

`grade.json` holds the score, late and excused status, each rubric criterion with
its rating, points and comment, and the submission comments. Staff appear as
`Instructor`, and students by token. Rubric wording is copied as you wrote it.
Files attached to comments are counted but not downloaded. A student who was
graded without submitting a file gets a `grade.json` alone.

Running an assignment again replaces the files from the last run.

## What it does

- Takes every file from the latest attempt, on file upload assignments only.
- Replaces names, OhioIDs, emails, SIS IDs and Canvas IDs found in the roster,
  including students who dropped. Classmates get their own tokens.
- Replaces other emails, phone numbers, SSNs, OhioIDs and PIDs with a label such
  as `[EMAIL]`.
- Replaces every image with a gray box, and clears author names and metadata.
- Checks each finished file again, and holds it if anything looks wrong.

Held for review: a classmate's first or last name on its own, password protected
files, macros, and types it cannot read (`.doc`, `.pkt`, `.pcap`, `.rar`, video).

## What it cannot do

It cannot recognize a nickname that Canvas does not list, a misspelled name, or a
student described without being named. Names that are common words, such as Will
or Page, are replaced in their owner's file only when capitalized; in a
classmate's file they are only noted in the report. Read a sample before relying
on a batch.

The result is pseudonymous, not anonymous. It is meant for internal use.

## Tests

`python -m pytest anonymizer/tests`
