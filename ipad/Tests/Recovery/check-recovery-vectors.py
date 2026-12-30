#!/usr/bin/env python3
"""Validate synthetic recovery vectors, with optional in-memory negative checks."""

import argparse
from copy import deepcopy
import json
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(items):
    result = {}
    for key, value in items:
        require(key not in result, f"duplicate JSON key {key}")
        result[key] = value
    return result


def validate_snapshot(snapshot, documents, revisions, where):
    require(isinstance(snapshot, list) and len(snapshot) == 2, f"{where}: invalid snapshot")
    document, revision = snapshot
    require(isinstance(document, str) and document in documents, f"{where}: unknown document")
    if revision is None:
        return
    require(isinstance(revision, str) and revision in revisions, f"{where}: unknown revision")
    record = revisions[revision]
    require(record["document"] == document, f"{where}: cross-document revision")
    require(record["complete"], f"{where}: incomplete revision")


def validate_revision(name, record, documents):
    require(isinstance(record, dict), f"{name}: revision is not an object")
    fields = {"document", "complete", "rows_cents", "stated_cents", "total_cents", "variance_cents"}
    require(set(record) == fields, f"{name}: invalid revision fields")
    require(record["document"] in documents, f"{name}: unknown revision document")
    require(type(record["complete"]) is bool, f"{name}: missing completeness")
    rows = record["rows_cents"]
    stated = record["stated_cents"]
    total = record["total_cents"]
    variance = record["variance_cents"]
    require(isinstance(rows, list) and all(type(row) is int for row in rows), f"{name}: invalid cents rows")
    require(stated is None or type(stated) is int, f"{name}: invalid stated cents")
    require(type(total) is int and total == sum(rows), f"{name}: computed total mismatch")
    require(variance is None or type(variance) is int, f"{name}: invalid variance cents")
    require(variance == (None if stated is None else total - stated), f"{name}: variance mismatch")


NON_RESUMES = {
    "inspect_offer", "begin_resume", "replace_document", "focus", "cancel",
    "release_pending_completion", "fault_and_relaunch", "inspect_candidate",
}
RESUMES = {"resume", "finish_resume", "resume_after_fault"}
WRITE_FAULTS = {
    "terminate-before-staging", "terminate-after-staging", "terminate-before-publication",
    "terminate-after-publication", "synthetic-exhaustion-before-publication",
    "synthetic-migration-interruption-before-publication",
}


def allowed_statuses(action, step, prior, vector, revisions, tick, where):
    if action in NON_RESUMES:
        return {"cancelled" if action == "cancel" else "unchanged"}
    candidate = step["candidate"]
    if candidate is None:
        require(action == "resume_after_fault", f"{where}: resume missing a candidate")
        complete = [name for name in vector["recoverable"] if revisions[name]["complete"]]
        require(not complete, f"{where}: candidate omitted despite a complete revision")
        return {"recovery_failure"} if vector["recoverable"] else {"recovery_failure", "no_candidate"}

    require(candidate in vector["recoverable"], f"{where}: candidate absent from the store")
    record = revisions[candidate]
    require(record["complete"], f"{where}: incomplete resume candidate")
    if prior[step["window"]][0] != record["document"]:
        return {"blocked"}
    if vector.get("expiry_classifications", {}).get(str(tick)) == "expired":
        if action == "finish_resume" and vector.get("unscored"):
            return {"restored", "blocked"}
        return {"blocked"}
    if action == "resume_after_fault":
        return {"restored", "recovery_failure"}
    return {"restored"}


def validate_vector(vector, documents, revisions):
    require(isinstance(vector, dict), "vector is not an object")
    name = vector["id"]
    require(isinstance(name, str) and name, "missing vector ID")
    available = vector["recoverable"]
    require(isinstance(available, list) and all(isinstance(rev, str) and rev in revisions for rev in available),
            f"{name}: invalid recoverable revisions")
    require(len(set(available)) == len(available), f"{name}: duplicate recoverable revision")
    windows = vector["initial_windows"]
    require(isinstance(windows, dict) and windows, f"{name}: missing windows")
    for window, snapshot in windows.items():
        validate_snapshot(snapshot, documents, revisions, f"{name}/{window}")
    tick = vector["initial_tick"]
    require(type(tick) is int, f"{name}: invalid initial tick")
    require(isinstance(vector["steps"], list) and vector["steps"], f"{name}: missing steps")
    pending = {}
    branches = [windows]

    for number, step in enumerate(vector["steps"], 1):
        where = f"{name} step {number}"
        require(isinstance(step, dict), f"{where}: step is not an object")
        action = step["action"]
        require(action in NON_RESUMES | RESUMES, f"{where}: unknown action")
        window = step.get("window")
        if action != "fault_and_relaunch":
            require(window in windows, f"{where}: unknown target window")
        candidate = step.get("candidate")
        if candidate is not None:
            require(isinstance(candidate, str) and candidate in available, f"{where}: unknown candidate")
        if action == "begin_resume":
            require(candidate is not None and revisions[candidate]["complete"], f"{where}: invalid pending candidate")
            require(window not in pending, f"{where}: window already has a pending resume")
            pending[window] = candidate
        if action == "finish_resume":
            require(candidate is not None and pending.get(window) == candidate, f"{where}: no matching pending resume")
            del pending[window]
        if action == "cancel":
            pending.pop(window, None)
        if action == "release_pending_completion":
            require(window not in pending, f"{where}: pending resume has not been cancelled")
        if action == "fault_and_relaunch":
            fault = step["fault"]
            require(fault in WRITE_FAULTS, f"{where}: invalid synthetic fault")
            last = step["attempted_revision"] if fault == "terminate-after-publication" else step["prior_complete"]
            require(available == ([last] if last else []), f"{where}: wrong last complete available revision")
        if action == "replace_document":
            validate_snapshot(step["replacement"], documents, revisions, where)
        next_tick = step.get("tick", tick)
        require(type(next_tick) is int and next_tick >= tick, f"{where}: invalid clock advance")
        tick = next_tick
        expected = step["expected"]
        require(isinstance(expected, list) and expected, f"{where}: missing expected observations")

        for observation in expected:
            snapshots = observation["windows"]
            require(isinstance(snapshots, dict) and snapshots.keys() == windows.keys(),
                    f"{where}: observation must cover every original window")
            for target, snapshot in snapshots.items():
                validate_snapshot(snapshot, documents, revisions, f"{where}/{target}")

        require(len({result["status"] for result in expected}) == len(expected),
                f"{where}: duplicate expected status")
        for prior in branches:
            allowed = allowed_statuses(action, step, prior, vector, revisions, tick, where)
            require({result["status"] for result in expected} == allowed, f"{where}: incorrect expected statuses")
            for observation in expected:
                expected_windows = dict(prior)
                if observation["status"] == "restored":
                    expected_windows[window] = [prior[window][0], candidate]
                if action == "replace_document":
                    expected_windows[window] = step["replacement"]
                require(observation["windows"] == expected_windows, f"{where}: wrong active state or another window changed")
        branches = [result["windows"] for result in expected]

    require(not pending, f"{name}: pending resume at end of vector")


def validate(data):
    require(isinstance(data, dict), "root is not an object")
    fields = {"source", "notation", "documents", "revisions", "unscored", "vectors"}
    require(set(data) == fields, "invalid fixture fields")
    require(all(isinstance(data[key], str) and data[key] for key in ("source", "notation")),
            "missing source or notation")
    documents = data["documents"]
    require(isinstance(documents, dict) and all(isinstance(name, str) for name in documents.values()),
            "invalid documents")
    require(len(documents) >= 2 and len(set(documents.values())) == 1, "same-name mismatch fixture is missing")
    revisions = data["revisions"]
    require(isinstance(revisions, dict) and revisions, "missing revisions")
    for name, record in revisions.items():
        validate_revision(name, record, documents)
    unscored = data["unscored"]
    require(isinstance(unscored, list) and unscored and all(isinstance(item, str) and item for item in unscored),
            "missing unscored policy choices")
    vectors = data["vectors"]
    require(isinstance(vectors, list) and vectors, "missing vectors")
    names = set()
    for vector in vectors:
        validate_vector(vector, documents, revisions)
        name = vector["id"]
        require(name not in names, f"duplicate vector ID {name}")
        names.add(name)
    require({name.split("-", 1)[0] for name in names} == {f"R{number}" for number in range(1, 9)},
            "missing or unknown scenario group")


def self_test(data):
    mutations = [
        ("cross-document revision", "R2-replaced-before-request", 0, "W1", ["B", "A2"]),
        ("partial revision", "R8-only-prefix", 1, "W1", ["A", "A2-prefix"]),
        ("wrong window modified", "R7-two-windows", 2, "W1", ["A", "A2"]),
        ("prior revision used after publication", "R3-terminate-after-publication-replacement", 1, "W1", ["A", "A1"]),
        ("early restore before explicit action", "R1-control", 0, "W1", ["A", "A1"]),
    ]
    for label, vector_id, index, window, replacement in mutations:
        altered = deepcopy(data)
        vector = next(item for item in altered["vectors"] if item["id"] == vector_id)
        vector["steps"][index]["expected"][-1]["windows"][window] = replacement
        expect_failure(altered, label)

    altered = deepcopy(data)
    altered["revisions"]["A2"]["variance_cents"] = 9
    expect_failure(altered, "incorrect variance")
    altered = deepcopy(data)
    altered["revisions"]["A1"]["total_cents"] = 0
    expect_failure(altered, "incorrect computed total")
    altered = deepcopy(data)
    altered["revisions"]["A1"]["variance_cents"] = 0
    expect_failure(altered, "absent stated total replaced by zero variance")
    altered = deepcopy(data)
    altered["revisions"]["B1"]["stated_cents"] = False
    expect_failure(altered, "boolean passed as cents")

    altered = deepcopy(data)
    vector = next(item for item in altered["vectors"] if item["id"] == "R8-only-prefix")
    vector["steps"][-1]["expected"][0]["status"] = "restored"
    expect_failure(altered, "explicit recovery failure replaced by success")
    altered = deepcopy(data)
    vector = next(item for item in altered["vectors"] if item["id"] == "R6-in-flight")
    vector["steps"][-1]["expected"].pop()
    expect_failure(altered, "unscored in-flight disposition fixed to one outcome")
    return len(mutations) + 6


def expect_failure(altered, label):
    try:
        validate(altered)
    except ValueError:
        print(f"Rejected: {label}")
    else:
        raise ValueError(f"negative check accepted: {label}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", nargs="?", type=Path, default=Path(__file__).with_name("recovery-vectors.json"))
    parser.add_argument("--self-test", action="store_true", help="also reject deliberately invalid in-memory variants")
    args = parser.parse_args()
    try:
        with args.fixture.open(encoding="utf-8") as stream:
            data = json.load(stream, object_pairs_hook=unique_object)
        validate(data)
        print(f"Validated {len(data['vectors'])} vectors across 8 scenario groups.")
        if args.self_test:
            number = self_test(data)
            print(f"Rejected all {number} deliberately invalid variants.")
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"Invalid recovery fixture: {error}\n")


if __name__ == "__main__":
    main()
