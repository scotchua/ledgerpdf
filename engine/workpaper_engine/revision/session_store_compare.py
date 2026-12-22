"""Versioned local comparison session persistence with reviewer journal & stale detection (Stage 7)."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from ..edit_copy_io import _publish_exclusively
from ..pdf_snapshot import read_pdf_snapshot
from .descriptors import RevisionInputError

SESSION_SCHEMA_VERSION = 1
ALLOWED_ACTIONS = frozenset({
    "pin", "exclude", "unpair", "rematch", "accept", "reject", "ignore", "defer", "comment",
})


def create_comparison_session(
    *,
    before_sha256: str,
    after_sha256: str,
    before_name: str,
    after_name: str,
    settings_hash: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": SESSION_SCHEMA_VERSION,
        "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "revision": 0,
        "beforeSha256": before_sha256.lower(),
        "afterSha256": after_sha256.lower(),
        "beforeName": before_name,
        "afterName": after_name,
        "settingsHash": settings_hash,
        "overrides": {
            "pins": [],
            "exclusions": {"before": [], "after": []},
            "unpaired": [],
            "accepted": [],
            "rejected": [],
        },
        "notes": [],
        "journal": [],
        "undone": [],
    }


def _recompute_overrides(journal: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    pins: list[list[int]] = []
    excl_b: set[int] = set()
    excl_a: set[int] = set()
    unpaired: set[tuple[int, int]] = set()
    accepted: set[tuple[int, int]] = set()
    rejected: set[tuple[int, int]] = set()
    notes: list[dict[str, Any]] = []

    for entry in journal:
        act = entry["action"]
        bi = entry.get("beforePage")
        ai = entry.get("afterPage")
        if act in ("pin", "rematch") and bi is not None and ai is not None:
            pins = [p for p in pins if p[0] != bi and p[1] != ai]
            pins.append([int(bi), int(ai)])
            unpaired.discard((int(bi), int(ai)))
            rejected.discard((int(bi), int(ai)))
        elif act == "unpair" and bi is not None and ai is not None:
            pins = [p for p in pins if p != [int(bi), int(ai)]]
            unpaired.add((int(bi), int(ai)))
            accepted.discard((int(bi), int(ai)))
        elif act == "exclude":
            if bi is not None:
                excl_b.add(int(bi))
            if ai is not None:
                excl_a.add(int(ai))
        elif act == "accept" and bi is not None and ai is not None:
            accepted.add((int(bi), int(ai)))
            rejected.discard((int(bi), int(ai)))
        elif act == "reject" and bi is not None and ai is not None:
            rejected.add((int(bi), int(ai)))
            accepted.discard((int(bi), int(ai)))
        elif act in ("ignore", "defer", "comment"):
            notes.append({
                "action": act,
                "beforePage": bi,
                "afterPage": ai,
                "reason": entry.get("reason", ""),
                "author": entry.get("author", ""),
                "actorKind": entry.get("actorKind", "human"),
                "at": entry.get("at", ""),
            })

    return {
        "pins": pins,
        "exclusions": {"before": sorted(excl_b), "after": sorted(excl_a)},
        "unpaired": [list(p) for p in sorted(unpaired)],
        "accepted": [list(p) for p in sorted(accepted)],
        "rejected": [list(p) for p in sorted(rejected)],
    }, notes


def record_reviewer_action(
    session: dict[str, Any],
    *,
    action: str,
    actor_kind: str = "human",
    author: str = "Reviewer",
    before_page: int | None = None,
    after_page: int | None = None,
    reason: str = "",
) -> dict[str, Any]:
    if action not in ALLOWED_ACTIONS:
        raise RevisionInputError("INVALID_ACTION", f"Unsupported reviewer action: {action}")
    if actor_kind not in ("human", "agent"):
        raise RevisionInputError("INVALID_ACTOR", "actorKind must be 'human' or 'agent'.")
    if action == "ignore" and not reason.strip():
        raise RevisionInputError("REASON_REQUIRED", "Ignoring a difference requires an explicit reason.")
    if actor_kind == "agent" and action in ("accept", "ignore"):
        # Agents may propose or comment, never finalize human acceptance/waiver!
        raise RevisionInputError("AGENT_SIGN_OFF_REFUSED", "An agent may not accept or ignore on behalf of a human reviewer.")

    out = json.loads(json.dumps(session))
    entry = {
        "seq": int(out["revision"]) + 1,
        "action": action,
        "actorKind": actor_kind,
        "author": author.strip() or ("Agent" if actor_kind == "agent" else "Reviewer"),
        "beforePage": before_page,
        "afterPage": after_page,
        "reason": reason.strip(),
        "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    out["journal"].append(entry)
    out["undone"] = []
    out["revision"] = entry["seq"]
    out["overrides"], out["notes"] = _recompute_overrides(out["journal"])
    return out


def undo_reviewer_action(session: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(session))
    if not out["journal"]:
        return out
    popped = out["journal"].pop()
    out["undone"].append(popped)
    out["revision"] = int(out["revision"]) + 1
    out["overrides"], out["notes"] = _recompute_overrides(out["journal"])
    return out


def redo_reviewer_action(session: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(session))
    if not out["undone"]:
        return out
    restored = out["undone"].pop()
    out["journal"].append(restored)
    out["revision"] = int(out["revision"]) + 1
    out["overrides"], out["notes"] = _recompute_overrides(out["journal"])
    return out


def save_comparison_session(session: dict[str, Any], output_path: str | Path) -> dict[str, Any]:
    """Atomically write a versioned comparison session JSON to a NEW file."""
    dest = Path(output_path).expanduser().resolve()
    if os.path.lexists(dest):
        raise RevisionInputError("OUTPUT_EXISTS", "Choose a new filename; existing files are never overwritten.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(session, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".lpdf-rev-session-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _publish_exclusively(tmp_name, dest)
    except FileExistsError:
        raise RevisionInputError("OUTPUT_EXISTS", "Destination file already exists.") from None
    except OSError as exc:
        raise RevisionInputError("WRITE_FAILED", f"Could not save session: {type(exc).__name__}") from None
    finally:
        Path(tmp_name).unlink(missing_ok=True)
    return {"outputPath": str(dest), "sha256": sha256(payload).hexdigest(), "bytes": len(payload)}


def load_comparison_session(
    session_path: str | Path,
    *,
    before_path: str | Path | None = None,
    after_path: str | Path | None = None,
) -> dict[str, Any]:
    """Reopen a saved comparison session and verify bound source bytes if supplied."""
    p = Path(session_path)
    try:
        raw = p.read_bytes()
        session = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise RevisionInputError("INVALID_SESSION", f"Could not load session: {type(exc).__name__}") from None
    if not isinstance(session, dict) or session.get("schemaVersion") != SESSION_SCHEMA_VERSION:
        raise RevisionInputError("UNSUPPORTED_SESSION_VERSION", "Unsupported comparison session schema version.")

    stale_reasons: list[str] = []
    if before_path is not None:
        try:
            _, cur_b = read_pdf_snapshot(str(before_path), operation="Verify comparison before source")
            if cur_b != session.get("beforeSha256"):
                stale_reasons.append("before_source_bytes_changed")
        except (OSError, ValueError):
            stale_reasons.append("before_source_unavailable")
    if after_path is not None:
        try:
            _, cur_a = read_pdf_snapshot(str(after_path), operation="Verify comparison after source")
            if cur_a != session.get("afterSha256"):
                stale_reasons.append("after_source_bytes_changed")
        except (OSError, ValueError):
            stale_reasons.append("after_source_unavailable")

    if stale_reasons:
        raise RevisionInputError("SOURCE_CHANGED", f"Session sources do not match verified bytes: {', '.join(stale_reasons)}")

    return session
