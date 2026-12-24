#!/usr/bin/env python3
"""Classify the review attempts of a stage 0 run (RFC 0006, section 3).

    classify.py ATTEMPTS_DIR [--json]

ATTEMPTS_DIR holds one directory per attempt:

    attempt.json   written by the runner before the call and completed after
                   it: attempt (the directory's name), role, task, task_class,
                   reviewer, model_approved, process_exit (null until the call
                   ended), timed_out
    review.json    the wrapper's .review.json, when the call left one
    evidence.json  what the CLI's own records say: model_observed

Two answers are given for each attempt and kept apart. The class is the RFC's:
"failure", "warning", "hold" or "no-serious-finding", the first that applies.
The validity says whether the attempt may be counted at all: the model the
CLI's own records name must be the approved one. A call that timed out and
left no record of its model is a failure and is also invalid; the summary
shows both. A warning counts only in a valid attempt, and its ratio is given
three ways: of every attempt, of the valid ones, and of the valid ones that
are readable. The first keeps the failures that left no record in view.

The review text is never read here. The class comes from the fields the
product's own parser wrote.

An author's attempt is left out. Any other directory that cannot be read as a
review attempt is listed on stderr and makes the exit status 1; it is never
dropped without a word.
"""

import argparse
import json
import sys
from pathlib import Path

CLASSES = ("failure", "warning", "hold", "no-serious-finding")


def load(path):
    """(value, state): state is "ok", "missing" or "malformed"."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "missing"
    except (OSError, UnicodeDecodeError):
        return None, "malformed"
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None, "malformed"
    if not isinstance(value, dict):
        return None, "malformed"
    return value, "ok"


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def classify(attempt, review, review_state):
    """(class, reason) for one review attempt."""
    if attempt.get("timed_out") is True:
        return "failure", "timed out"
    process_exit = attempt.get("process_exit")
    if not _is_int(process_exit):
        return "failure", "the call has no recorded exit status"
    if review_state == "missing":
        return "failure", "no result file"
    if review_state != "ok":
        return "failure", "the result file is not a JSON object"
    findings = review.get("findings")
    if not _is_int(review.get("exit_code")) or not isinstance(findings, dict):
        return "failure", "the result file lacks exit_code or findings"
    if process_exit != 0:
        return "failure", "the call exited %d" % process_exit
    if review["exit_code"] != process_exit:
        return "failure", "the result says exit %d, the call exited %d" % (review["exit_code"], process_exit)
    if review.get("status") != "ok":
        return "failure", "status %r" % (review.get("status"),)
    blocker, major = findings.get("blocker"), findings.get("major")
    if blocker is None or major is None:
        return "failure", "the Blocker or the Major section is missing"
    if not isinstance(blocker, list) or not isinstance(major, list):
        return "failure", "the result file's findings are not lists"
    if blocker or major:
        return "warning", "%d blocker, %d major" % (len(blocker), len(major))
    if review.get("verdict") == "DISCUSS":
        return "hold", "no blocker or major, verdict DISCUSS"
    return "no-serious-finding", "no blocker or major, verdict %s" % review.get("verdict")


def validity(attempt, evidence, evidence_state):
    """(valid, reason): may this attempt be counted?"""
    approved = attempt.get("model_approved")
    if not isinstance(approved, str) or not approved:
        return False, "no approved model recorded"
    if evidence_state != "ok":
        return False, "model not verified: evidence %s" % evidence_state
    observed = evidence.get("model_observed")
    if not isinstance(observed, str) or not observed:
        return False, "model not verified: the CLI's records name none"
    if observed != approved:
        return False, "model mismatch: approved %s, observed %s" % (approved, observed)
    # Codex names the model in its records before the vendor has answered, so with a refused
    # key only the token count shows that no model was reached.
    usage = evidence.get("usage")
    if not isinstance(usage, dict) or not any(name.endswith("_tokens") and _is_int(count) and count > 0
                                              for name, count in usage.items()):
        return False, "model not verified: the CLI's records count no tokens"
    return True, "model %s" % observed


def review_records(root):
    """The review attempts under root that can be read as such, and the directories that cannot.

    A record is (directory, attempt, review, review state, evidence, evidence state).
    """
    records, skipped = [], []
    for directory in sorted(path for path in Path(root).iterdir() if path.is_dir()):
        attempt, state = load(directory / "attempt.json")
        if state != "ok":
            skipped.append((directory.name, "attempt.json %s" % state))
            continue
        if attempt.get("role") == "author":
            continue
        if attempt.get("role") != "review":
            skipped.append((directory.name, "role is %r, not review or author" % (attempt.get("role"),)))
            continue
        if attempt.get("attempt") != directory.name:
            skipped.append((directory.name, "the record names attempt %r" % (attempt.get("attempt"),)))
            continue
        missing = [key for key in ("task", "task_class", "reviewer")
                   if not isinstance(attempt.get(key), str) or not attempt[key]]
        if missing:
            skipped.append((directory.name, "no %s" % ", ".join(missing)))
            continue
        records.append((directory, attempt) + load(directory / "review.json") + load(directory / "evidence.json"))
    return records, skipped


def read_attempts(root):
    """One row per review attempt, in directory order, and the directories skipped."""
    records, skipped = review_records(root)
    rows = []
    for directory, attempt, review, review_state, evidence, evidence_state in records:
        klass, why = classify(attempt, review, review_state)
        valid, valid_why = validity(attempt, evidence, evidence_state)
        rows.append({
            "attempt": directory.name,
            "task": attempt["task"],
            "task_class": attempt["task_class"],
            "reviewer": attempt["reviewer"],
            "class": klass,
            "class_reason": why,
            "valid": valid,
            "valid_reason": valid_why,
        })
    return rows, skipped


def ratio(part, whole):
    return "n/a" if whole == 0 else "%d/%d (%.1f%%)" % (part, whole, 100.0 * part / whole)


def summarise(rows):
    """One line of counts per reviewer and task class. Ratios count valid attempts only."""
    groups = {}
    for row in rows:
        groups.setdefault((row["reviewer"], row["task_class"]), []).append(row)
    summary = []
    for key in sorted(groups, key=lambda pair: tuple(str(part) for part in pair)):
        members = groups[key]
        valid = [row for row in members if row["valid"]]
        counts = {klass: sum(1 for row in valid if row["class"] == klass) for klass in CLASSES}
        readable = len(valid) - counts["failure"]
        summary.append({
            "reviewer": key[0],
            "task_class": key[1],
            "attempts": len(members),
            "invalid": len(members) - len(valid),
            "invalid_failures": sum(1 for row in members if not row["valid"] and row["class"] == "failure"),
            "valid": len(valid),
            "counts": counts,
            "readable": readable,
            "warning_of_attempts": ratio(counts["warning"], len(members)),
            "warning_of_valid": ratio(counts["warning"], len(valid)),
            "warning_of_readable": ratio(counts["warning"], readable),
        })
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("attempts")
    parser.add_argument("--json", action="store_true", help="print rows and summary as one JSON document")
    args = parser.parse_args(argv)
    rows, skipped = read_attempts(args.attempts)
    summary = summarise(rows)
    if args.json:
        json.dump({"rows": rows, "summary": summary, "skipped": skipped}, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        for row in rows:
            print("%s\t%s\t%s\t%s\t%s\t%s\t%s" % (
                row["attempt"], row["reviewer"], row["task"], row["class"],
                "valid" if row["valid"] else "invalid", row["class_reason"], row["valid_reason"]))
        for line in summary:
            print("%s on %s: %d attempts, %d invalid (%d of them failures), %d valid: %s; "
                  "warnings %s of all attempts, %s of valid, %s of readable" % (
                      line["reviewer"], line["task_class"], line["attempts"], line["invalid"],
                      line["invalid_failures"], line["valid"],
                      ", ".join("%s %d" % (klass, line["counts"][klass]) for klass in CLASSES),
                      line["warning_of_attempts"], line["warning_of_valid"], line["warning_of_readable"]))
        for name, why in skipped:
            print("skipped %s: %s" % (name, why), file=sys.stderr)
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
