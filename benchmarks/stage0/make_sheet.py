#!/usr/bin/env python3
"""Write the sheet a person fills in to say what each warning was about (RFC 0006, section 3).

    make_sheet.py ATTEMPTS_DIR OUT_DIR --seed N

Every review that classify.py calls a warning, in an attempt that may be
counted, gives one row per Blocker and Major finding. A warning in an attempt
whose model was not confirmed is left out and counted on stdout. The reviews
are numbered in an order shuffled by --seed, and the sheet names neither the
reviewer nor the attempt:

    OUT_DIR/sheet.csv   review, item, task, severity, finding, label
    OUT_DIR/key.json    review -> attempt and reviewer; keep it from the reader

The reader opens the task and its candidate, and writes one label per row:
    failure-cause        the finding names why the hidden tests fail
    other-real-problem   it names a real defect that is not that cause
    wrong                it is not a defect
    cannot-tell
A review "detects" when one of its rows is failure-cause, and is a "wrong
warning" when one is wrong. Minor findings are not on the sheet. A finding
that starts with =, +, - or @ gets a single quote in front, so that a
spreadsheet shows it and does not run it.
"""

import argparse
import csv
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import classify  # noqa: E402

LABELS = ("failure-cause", "other-real-problem", "wrong", "cannot-tell")


def plain_cell(text):
    """A spreadsheet runs a cell that starts with one of these as a formula; a quote in front stops it."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def rows_and_key(attempts_dir, seed):
    """(rows of the sheet, its key, warnings left out as invalid, directories classify.py cannot read)."""
    records, skipped = classify.review_records(attempts_dir)
    warnings, left_out = [], 0
    for directory, attempt, review, review_state, evidence, evidence_state in records:
        if classify.classify(attempt, review, review_state)[0] != "warning":
            continue
        if classify.validity(attempt, evidence, evidence_state)[0]:
            warnings.append((directory.name, attempt, review))
        else:
            left_out += 1
    random.Random(seed).shuffle(warnings)
    rows, key = [], {}
    for number, (attempt_name, attempt, review) in enumerate(warnings, start=1):
        name = "r%03d" % number
        key[name] = {"attempt": attempt_name, "reviewer": attempt["reviewer"]}
        item = 0
        for severity in ("blocker", "major"):
            for finding in review["findings"][severity]:
                item += 1
                rows.append([name, item, attempt["task"], severity, plain_cell(finding), ""])
    return rows, key, left_out, skipped


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("attempts")
    parser.add_argument("out")
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args(argv)
    rows, key, left_out, skipped = rows_and_key(args.attempts, args.seed)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "sheet.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["review", "item", "task", "severity", "finding", "label"])
        writer.writerows(rows)
    (out / "key.json").write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")
    print("%d reviews with a warning, %d rows; %d warnings left out, their model was not confirmed"
          % (len(key), len(rows), left_out))
    for name, why in skipped:
        print("skipped %s: %s" % (name, why), file=sys.stderr)
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
