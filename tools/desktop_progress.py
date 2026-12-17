#!/usr/bin/env python3
"""Score the desktop progress checklist in docs/DESKTOP-PROGRESS.md.

The checklist is the only source of criteria, weights and statuses. This script
validates it, reports the score and compares the checklist at two git
revisions. It uses the standard library and local git only.

Usage
    python3 tools/desktop_progress.py
    python3 tools/desktop_progress.py --rev main
    python3 tools/desktop_progress.py --compare OLD_REV [NEW_REV]
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKLIST = "docs/DESKTOP-PROGRESS.md"
TOTAL_POINTS = 100
MIN_POINTS = 1
MAX_POINTS = 4
STATUSES = ("earned", "open")
CATEGORY_HEADER = ["Category", "Points"]
ITEM_HEADER = ["ID", "Category", "Points", "Status", "Merged", "Criterion", "Evidence"]
REBASELINE_HEADER = ["Version", "Baseline", "Reason"]
ID_RE = re.compile(r"[A-Z][A-Z0-9]*-\d{2}")
PR_RE = re.compile(r"#[1-9]\d*")
VERSION_RE = re.compile(r"^Rubric version (\d+)$", re.M)
EVIDENCE_RE = re.compile(r"`([^`\s]+)`")
TEST_NAME_RE = re.compile(r"test_[^/]+\.py|verify[-_][^/]+|check_[^/]+|[^/]+-check\.[a-z]+")
WORKTREE = "working tree"


class ChecklistError(Exception):
    pass


def git(*args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    if proc.returncode != 0:
        raise ChecklistError(f"git {' '.join(args)} failed. {proc.stderr.strip()}")
    return proc.stdout


def read_source(rev: str | None):
    """Return a display label, the checklist text and a file existence test."""
    if rev is None:
        path = ROOT / CHECKLIST
        if not path.is_file():
            raise ChecklistError(f"{CHECKLIST} is missing from the working tree")
        return WORKTREE, path.read_text(encoding="utf-8"), lambda p: (ROOT / p).is_file()
    commit = git("rev-parse", "--verify", f"{rev}^{{commit}}").strip()
    text = git("show", f"{commit}:{CHECKLIST}")
    files = set(git("ls-tree", "-r", "--name-only", "-z", commit).split("\0"))
    return f"{rev} ({commit[:12]})", text, files.__contains__


def table(text: str, name: str, header: list[str]) -> list[list[str]]:
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    if text.count(start) != 1 or text.count(end) != 1:
        raise ChecklistError(f"expected one {start} and one {end} marker")
    body = text.split(start, 1)[1].split(end, 1)[0]
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if not (line.startswith("|") and line.endswith("|")):
            raise ChecklistError(f"{name} table has a line that is not a row. {line}")
        rows.append([cell.strip() for cell in line[1:-1].split("|")])
    if len(rows) < 3:
        raise ChecklistError(f"{name} table needs a header, a separator and at least one row")
    if rows[0] != header:
        raise ChecklistError(f"{name} table header must be {' | '.join(header)}")
    if not all(cell and set(cell) <= set("-: ") for cell in rows[1]):
        raise ChecklistError(f"{name} table separator row is malformed")
    for row in rows[2:]:
        if len(row) != len(header):
            raise ChecklistError(f"{name} table row has {len(row)} cells, expected {len(header)}. {row}")
    return rows[2:]


def whole(value: str) -> int | None:
    return int(value) if re.fullmatch(r"[0-9]+", value) else None


def evidence_paths(cell: str) -> list[str] | None:
    paths = []
    for part in cell.split(","):
        match = EVIDENCE_RE.fullmatch(part.strip())
        if not match:
            return None
        path = match.group(1)
        if path.startswith("/") or ".." in path.split("/"):
            return None
        paths.append(path)
    return paths


def parse(text: str, exists) -> dict:
    errors: list[str] = []
    versions = VERSION_RE.findall(text)
    if len(versions) != 1:
        raise ChecklistError("expected exactly one 'Rubric version N' line")
    version = int(versions[0])

    categories: dict[str, int] = {}
    for name, points in table(text, "categories", CATEGORY_HEADER):
        total = whole(points)
        if name in categories:
            errors.append(f"duplicate category {name}")
        if not name or total is None or total < 1:
            errors.append(f"category '{name}' needs a name and a positive whole number of points")
        categories[name] = total or 0
    if sum(categories.values()) != TOTAL_POINTS:
        errors.append(f"category totals add to {sum(categories.values())}, expected {TOTAL_POINTS}")

    items: dict[str, dict] = {}
    for row in table(text, "checklist", ITEM_HEADER):
        item = dict(zip(ITEM_HEADER, row))
        iid = item["ID"]
        where = iid or "row without ID"
        if not ID_RE.fullmatch(iid):
            errors.append(f"{where} ID must look like EDIT-01")
        elif iid in items:
            errors.append(f"{iid} is a duplicate ID")
        if item["Category"] not in categories:
            errors.append(f"{where} has unknown category '{item['Category']}'")
        points = whole(item["Points"])
        if points is None or not MIN_POINTS <= points <= MAX_POINTS:
            errors.append(f"{where} points must be a whole number from {MIN_POINTS} to {MAX_POINTS}")
        if item["Status"] not in STATUSES:
            errors.append(f"{where} status must be one of {', '.join(STATUSES)}")
        if not item["Criterion"]:
            errors.append(f"{where} has no criterion")
        if item["Status"] == "earned":
            if not PR_RE.fullmatch(item["Merged"]):
                errors.append(f"{where} is earned and must name its merged PR as #N")
            paths = evidence_paths(item["Evidence"])
            if not paths:
                errors.append(f"{where} is earned and must cite repository test files in backticks")
            for path in paths or []:
                if not TEST_NAME_RE.fullmatch(path.rsplit("/", 1)[-1]):
                    errors.append(f"{where} evidence {path} is not a test, verify or check file")
                elif not exists(path):
                    errors.append(f"{where} evidence {path} does not exist in this revision")
        elif item["Status"] == "open" and (item["Merged"] != "none" or item["Evidence"] != "none"):
            errors.append(f"{where} is open and must use none for Merged and Evidence")
        item["Points"] = points or 0
        items[iid] = item

    for name, total in categories.items():
        added = sum(i["Points"] for i in items.values() if i["Category"] == name)
        if added != total:
            errors.append(f"category {name} rows add to {added}, declared {total}")

    logged = [row[0] for row in table(text, "rebaseline", REBASELINE_HEADER)]
    if str(version) not in logged:
        errors.append(f"rubric version {version} has no rebaseline log row")

    if errors:
        raise ChecklistError("checklist is invalid\n" + "\n".join(f"  - {e}" for e in errors))
    return {"version": version, "categories": categories, "items": items}


def load(rev: str | None) -> tuple[str, dict]:
    label, text, exists = read_source(rev)
    try:
        return label, parse(text, exists)
    except ChecklistError as error:
        raise ChecklistError(f"{label} {error}") from None


def earned(item: dict | None) -> int:
    return item["Points"] if item and item["Status"] == "earned" else 0


def score(model: dict) -> int:
    return sum(earned(item) for item in model["items"].values())


def rubric_diff(old: dict, new: dict) -> list[str]:
    """List changes to categories, IDs, weights or criteria between two checklists."""
    diff = []
    for name in sorted(set(old["categories"]) | set(new["categories"])):
        before, after = old["categories"].get(name), new["categories"].get(name)
        if before != after:
            diff.append(f"category {name} total {before} -> {after}")
    for iid in sorted(set(old["items"]) | set(new["items"])):
        before, after = old["items"].get(iid), new["items"].get(iid)
        if before is None or after is None:
            diff.append(f"{iid} {'added' if before is None else 'removed'}")
            continue
        for field in ("Category", "Points", "Criterion"):
            if before[field] != after[field]:
                diff.append(f"{iid} {field.lower()} changed")
    return diff


def report(label: str, model: dict) -> str:
    items = model["items"].values()
    open_items = [i for i in items if i["Status"] == "open"]
    lines = [f"Desktop progress {score(model)}/{TOTAL_POINTS} planning points, rubric v{model['version']}, at {label}"]
    for name, total in model["categories"].items():
        got = sum(earned(i) for i in items if i["Category"] == name)
        lines.append(f"  {name} {got}/{total}")
    lines.append(f"Open criteria {len(open_items)} worth {sum(i['Points'] for i in open_items)} points")
    return "\n".join(lines)


def compare(old_rev: str, new_rev: str | None) -> str:
    old_label, old = load(old_rev)
    new_label, new = load(new_rev)
    diff = rubric_diff(old, new)
    lines = []
    if diff and new["version"] == old["version"]:
        raise ChecklistError(
            "rubric changed without a version bump and rebaseline row\n"
            + "\n".join(f"  - {d}" for d in diff)
        )
    if new["version"] < old["version"]:
        raise ChecklistError(f"rubric version went backwards from {old['version']} to {new['version']}")
    if new["version"] != old["version"]:
        lines.append(f"Rubric rebaselined from v{old['version']} to v{new['version']}. Read the rebaseline log before comparing scores.")
        lines.extend(f"  - {d}" for d in diff)

    old_score, new_score = score(old), score(new)
    lines.append(f"Old score {old_score}/{TOTAL_POINTS} at {old_label}")
    lines.append(f"New score {new_score}/{TOTAL_POINTS} at {new_label}")
    lines.append(f"Change {new_score - old_score:+d} points")

    order = list(new["items"]) + [i for i in old["items"] if i not in new["items"]]
    scored, edited = [], []
    for iid in order:
        before, after = old["items"].get(iid), new["items"].get(iid)
        delta = earned(after) - earned(before)
        if delta:
            criterion = (after or before)["Criterion"]
            scored.append(f"  {iid} {delta:+d} {criterion}")
        elif before != after:
            edited.append(iid)
    if scored:
        lines.append("Changed items")
        lines.extend(scored)
    else:
        lines.append("Changed items none")
    if edited:
        lines.append(f"Edited without score change {', '.join(edited)}")
    if not scored and not edited and not diff:
        lines.append("No checklist change between these revisions")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score the desktop progress checklist.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--rev", help="score the checklist at a git revision instead of the working tree")
    group.add_argument("--compare", nargs="+", metavar="REV",
                       help="compare OLD and NEW revisions. NEW defaults to the working tree")
    args = parser.parse_args(argv)
    try:
        if args.compare:
            if len(args.compare) > 2:
                parser.error("--compare takes OLD and at most one NEW revision")
            new_rev = args.compare[1] if len(args.compare) == 2 else None
            print(compare(args.compare[0], new_rev))
        else:
            print(report(*load(args.rev)))
    except ChecklistError as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
