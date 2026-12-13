"""Milestone 42: Agent & Human Collaboration Workflow Engine.

Enforces clear human-in-the-loop authority boundaries:
- Agents may generate source-backed proposals with explanations, confidence,
  and change comparisons, and deliberately escalate ambiguities.
- Agents are STRICTLY FORBIDDEN from accepting, rejecting, or resolving
  human-review requirements or impersonating a human reviewer.
- Humans may accept, reject, or accept with edits, creating immutable persistent
  review history.
- Optimistic concurrency revision tokens prevent silent overwrites during
  concurrent human and agent editing.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import DocumentIntelligenceError
from .ir import SourceRef


@dataclass
class AgentProposal:
    proposal_id: str
    target_key: str  # e.g. "table:t1:cell:2,2" or "tax:W-2:box:1"
    agent_id: str
    current_value: str
    proposed_value: str
    explanation: str
    confidence: float
    source_refs: list[dict[str, Any]]
    requires_human_review: bool = True
    escalated_ambiguity: bool = False
    status: str = "pending_human_review"  # pending_human_review | accepted | accepted_with_edits | rejected
    final_value: str | None = None
    reviewed_by_human: str | None = None
    reviewer_note: str = ""
    base_revision: int = 0
    created_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    resolved_utc: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposalId": self.proposal_id,
            "targetKey": self.target_key,
            "agentId": self.agent_id,
            "currentValue": self.current_value,
            "proposedValue": self.proposed_value,
            "explanation": self.explanation,
            "confidence": round(self.confidence, 4),
            "sourceRefs": self.source_refs,
            "requiresHumanReview": self.requires_human_review,
            "escalatedAmbiguity": self.escalated_ambiguity,
            "status": self.status,
            "finalValue": self.final_value,
            "reviewedByHuman": self.reviewed_by_human,
            "reviewerNote": self.reviewer_note,
            "baseRevision": self.base_revision,
            "createdUtc": self.created_utc,
            "resolvedUtc": self.resolved_utc,
            "diff": {"before": self.current_value, "proposed": self.proposed_value, "after": self.final_value},
        }


@dataclass
class ReviewHistoryEntry:
    entry_id: str
    timestamp_utc: str
    actor_id: str
    actor_role: str  # "human" | "agent"
    action: str
    proposal_id: str
    details: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "entryId": self.entry_id,
            "timestampUtc": self.timestamp_utc,
            "actorId": self.actor_id,
            "actorRole": self.actor_role,
            "action": self.action,
            "proposalId": self.proposal_id,
            "details": self.details,
        }


class CollaborationSession:
    """Persistent human-and-agent collaboration workspace with strict role & concurrency guards."""

    def __init__(
        self,
        document_id: str,
        *,
        initial_values: dict[str, str] | None = None,
        open_exceptions: list[str] | None = None,
    ) -> None:
        self.document_id = document_id
        self.revision: int = 1
        self.values: dict[str, str] = dict(initial_values or {})
        self.open_exceptions: list[str] = list(open_exceptions or [])
        self.resolved_exceptions: dict[str, dict[str, Any]] = {}
        self.proposals: dict[str, AgentProposal] = {}
        self.history: list[ReviewHistoryEntry] = []
        self._undo_stack: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []

    def _log(self, actor_id: str, actor_role: str, action: str, proposal_id: str, details: dict[str, Any]) -> None:
        self.history.append(
            ReviewHistoryEntry(
                entry_id=f"rev_{uuid.uuid4().hex[:8]}",
                timestamp_utc=datetime.now(timezone.utc).isoformat(),
                actor_id=actor_id,
                actor_role=actor_role,
                action=action,
                proposal_id=proposal_id,
                details=details,
            )
        )

    def apply_human_edit(
        self,
        *,
        target_key: str,
        new_value: str,
        reviewer_id: str,
        actor_role: str = "human",
        note: str = "",
        expected_revision: int | None = None,
    ) -> int:
        """Apply a direct human edit, advancing the revision so stale agents must reload."""
        if actor_role.strip().lower() != "human":
            raise DocumentIntelligenceError(
                "AGENT_CANNOT_IMPERSONATE_HUMAN",
                "An AI agent cannot apply direct human edits without proposal review.",
            )
        if not reviewer_id or reviewer_id.strip().lower().startswith(("agent", "bot", "mcp")):
            raise DocumentIntelligenceError(
                "INVALID_HUMAN_REVIEWER_ID",
                "Human reviewer identity required to edit a workpaper value.",
            )
        if expected_revision is not None and expected_revision != self.revision:
            raise DocumentIntelligenceError(
                "CONCURRENT_EDIT_CONFLICT",
                f"Concurrent edit detected (expected rev {expected_revision}, current rev {self.revision}).",
            )
        prev = self.values.get(target_key, "")
        self._undo_stack.append({"kind": "value", "key": target_key, "before": prev, "after": new_value})
        self._redo_stack.clear()
        self.values[target_key] = new_value
        self.revision += 1
        self._log(
            reviewer_id,
            "human",
            "human_direct_edit",
            f"direct:{target_key}",
            {"targetKey": target_key, "before": prev, "after": new_value, "note": note, "newRevision": self.revision},
        )
        return self.revision

    def resolve_exception(
        self,
        exception_id: str,
        *,
        reviewer_id: str,
        actor_role: str = "human",
        note: str = "",
    ) -> None:
        """Resolve a single named exception while leaving all other open exceptions untouched."""
        if actor_role.strip().lower() != "human":
            raise DocumentIntelligenceError(
                "AGENT_CANNOT_IMPERSONATE_HUMAN",
                "An AI agent cannot resolve or clear a human-review exception.",
            )
        if not reviewer_id or reviewer_id.strip().lower().startswith(("agent", "bot", "mcp")):
            raise DocumentIntelligenceError(
                "INVALID_HUMAN_REVIEWER_ID",
                "Human reviewer identity required to resolve an exception.",
            )
        if exception_id not in self.open_exceptions:
            raise DocumentIntelligenceError("EXCEPTION_NOT_FOUND", f"Open exception '{exception_id}' not found.")
        self.open_exceptions.remove(exception_id)
        self.resolved_exceptions[exception_id] = {
            "reviewerId": reviewer_id,
            "note": note,
            "resolvedUtc": datetime.now(timezone.utc).isoformat(),
        }
        self._undo_stack.append({"kind": "exception", "exception_id": exception_id, "meta": self.resolved_exceptions[exception_id]})
        self._redo_stack.clear()
        self.revision += 1
        self._log(reviewer_id, "human", "human_resolve_exception", exception_id, {"note": note, "newRevision": self.revision})

    def undo(self, *, reviewer_id: str, actor_role: str = "human") -> bool:
        if actor_role.strip().lower() != "human":
            raise DocumentIntelligenceError("AGENT_CANNOT_IMPERSONATE_HUMAN", "Only human reviewers can undo edits.")
        if not self._undo_stack:
            return False
        op = self._undo_stack.pop()
        if op["kind"] == "value":
            self.values[op["key"]] = op["before"]
        elif op["kind"] == "exception":
            eid = op["exception_id"]
            self.resolved_exceptions.pop(eid, None)
            if eid not in self.open_exceptions:
                self.open_exceptions.append(eid)
        self._redo_stack.append(op)
        self.revision += 1
        self._log(reviewer_id, "human", "human_undo", op.get("key") or op.get("exception_id", ""), {"newRevision": self.revision})
        return True

    def redo(self, *, reviewer_id: str, actor_role: str = "human") -> bool:
        if actor_role.strip().lower() != "human":
            raise DocumentIntelligenceError("AGENT_CANNOT_IMPERSONATE_HUMAN", "Only human reviewers can redo edits.")
        if not self._redo_stack:
            return False
        op = self._redo_stack.pop()
        if op["kind"] == "value":
            self.values[op["key"]] = op["after"]
        elif op["kind"] == "exception":
            eid = op["exception_id"]
            if eid in self.open_exceptions:
                self.open_exceptions.remove(eid)
            self.resolved_exceptions[eid] = op["meta"]
        self._undo_stack.append(op)
        self.revision += 1
        self._log(reviewer_id, "human", "human_redo", op.get("key") or op.get("exception_id", ""), {"newRevision": self.revision})
        return True

    def submit_agent_proposal(
        self,
        *,
        agent_id: str,
        target_key: str,
        current_value: str,
        proposed_value: str,
        explanation: str,
        confidence: float,
        source_refs: list[SourceRef] | None = None,
        escalated_ambiguity: bool = False,
        expected_revision: int | None = None,
    ) -> AgentProposal:
        if expected_revision is not None and expected_revision != self.revision:
            raise DocumentIntelligenceError(
                "CONCURRENT_EDIT_CONFLICT",
                f"Document revision advanced ({expected_revision} -> {self.revision}); reload before proposing.",
            )
        pid = f"prop_{uuid.uuid4().hex[:10]}"
        prop = AgentProposal(
            proposal_id=pid,
            target_key=target_key,
            agent_id=agent_id,
            current_value=current_value,
            proposed_value=proposed_value,
            explanation=explanation,
            confidence=max(0.0, min(1.0, float(confidence))),
            source_refs=[sr.to_dict() for sr in (source_refs or [])],
            requires_human_review=True,
            escalated_ambiguity=escalated_ambiguity,
            base_revision=self.revision,
        )
        self.proposals[pid] = prop
        self._log(agent_id, "agent", "escalate_ambiguity" if escalated_ambiguity else "propose_change", pid, {
            "targetKey": target_key,
            "currentValue": current_value,
            "proposedValue": proposed_value,
            "confidence": prop.confidence,
        })
        return prop

    def human_decide(
        self,
        proposal_id: str,
        *,
        reviewer_id: str,
        actor_role: str,
        decision: str,  # "accept" | "accept_with_edits" | "reject"
        edited_value: str | None = None,
        note: str = "",
        expected_revision: int | None = None,
    ) -> AgentProposal:
        """Apply a human reviewer decision — STRICTLY rejects agent impersonation or stale revisions!"""
        if actor_role.strip().lower() != "human":
            raise DocumentIntelligenceError(
                "AGENT_CANNOT_IMPERSONATE_HUMAN",
                "An AI agent cannot accept, reject, or resolve a human-review proposal.",
            )
        if not reviewer_id or reviewer_id.strip().lower().startswith(("agent", "bot", "mcp")):
            raise DocumentIntelligenceError(
                "INVALID_HUMAN_REVIEWER_ID",
                "Human reviewer identity required to resolve a review proposal.",
            )
        if expected_revision is not None and expected_revision != self.revision:
            raise DocumentIntelligenceError(
                "CONCURRENT_EDIT_CONFLICT",
                f"Concurrent edit detected (expected rev {expected_revision}, current rev {self.revision}).",
            )
        prop = self.proposals.get(proposal_id)
        if prop is None:
            raise DocumentIntelligenceError("PROPOSAL_NOT_FOUND", f"Unknown proposal '{proposal_id}'.")
        if prop.status != "pending_human_review":
            raise DocumentIntelligenceError("PROPOSAL_ALREADY_DECIDED", f"Proposal '{proposal_id}' already decided ({prop.status}).")

        dec = decision.strip().lower()
        if dec == "accept":
            prop.status = "accepted"
            prop.final_value = prop.proposed_value
        elif dec == "accept_with_edits":
            if edited_value is None:
                raise DocumentIntelligenceError("EDITED_VALUE_REQUIRED", "edited_value is required for accept_with_edits.")
            prop.status = "accepted_with_edits"
            prop.final_value = edited_value
        elif dec == "reject":
            prop.status = "rejected"
            prop.final_value = prop.current_value
        else:
            raise DocumentIntelligenceError("INVALID_DECISION", f"Unsupported decision '{decision}'.")

        if dec in ("accept", "accept_with_edits"):
            prev_val = self.values.get(prop.target_key, prop.current_value)
            self._undo_stack.append({"kind": "value", "key": prop.target_key, "before": prev_val, "after": prop.final_value})
            self._redo_stack.clear()
            self.values[prop.target_key] = prop.final_value

        prop.reviewed_by_human = reviewer_id
        prop.reviewer_note = note
        prop.resolved_utc = datetime.now(timezone.utc).isoformat()
        self.revision += 1
        self._log(reviewer_id, "human", f"human_{dec}", proposal_id, {
            "finalValue": prop.final_value,
            "note": note,
            "newRevision": self.revision,
        })
        return prop

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "documentId": self.document_id,
            "revision": self.revision,
            "values": self.values,
            "openExceptions": self.open_exceptions,
            "resolvedExceptions": self.resolved_exceptions,
            "proposals": [pr.to_dict() for pr in self.proposals.values()],
            "history": [h.to_dict() for h in self.history],
        }
        p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return p
