"""Multi-level undo/redo session manager, evidence preservation, and atomic copy publication."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from typing import Any, Callable

import pikepdf

from .. import session_store
from ..edit_copy import next_evidence_revisions, read_edit_provenance, write_edit_provenance
from ..edit_copy_io import publish_new_pdf, require_current_snapshot
from .models import NativeEditRefusal


@dataclass
class EditStep:
    """One reversible native-editing operation and its resulting PDF byte snapshot."""

    op_kind: str
    page_index: int
    summary: str
    params: dict[str, Any]
    before_bytes: bytes
    after_bytes: bytes
    metadata: dict[str, Any]


class EditSession:
    """In-memory command-history manager supporting multi-level undo/redo and safe save."""

    def __init__(self, source_bytes: bytes, source_path: str | None = None) -> None:
        self.source_bytes = source_bytes
        self.source_path = source_path
        self.source_sha256 = sha256(source_bytes).hexdigest()
        self._undo_stack: list[EditStep] = []
        self._redo_stack: list[EditStep] = []

    @property
    def current_bytes(self) -> bytes:
        return self._undo_stack[-1].after_bytes if self._undo_stack else self.source_bytes

    @property
    def current_sha256(self) -> str:
        return sha256(self.current_bytes).hexdigest()

    @property
    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    @property
    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    @property
    def history(self) -> list[dict[str, Any]]:
        return [
            {
                "opKind": step.op_kind,
                "pageIndex": step.page_index,
                "summary": step.summary,
                "metadata": step.metadata,
            }
            for step in self._undo_stack
        ]

    def apply(
        self,
        op_kind: str,
        page_index: int,
        summary: str,
        params: dict[str, Any],
        executor: Callable[[bytes], tuple[bytes, dict[str, Any]]],
    ) -> dict[str, Any]:
        before = self.current_bytes
        after, meta = executor(before)
        step = EditStep(
            op_kind=op_kind,
            page_index=page_index,
            summary=summary,
            params=params,
            before_bytes=before,
            after_bytes=after,
            metadata=meta,
        )
        self._undo_stack.append(step)
        self._redo_stack.clear()
        return meta

    def undo(self) -> EditStep:
        if not self._undo_stack:
            raise NativeEditRefusal("NOTHING_TO_UNDO", "There are no edits to undo.")
        step = self._undo_stack.pop()
        self._redo_stack.append(step)
        return step

    def redo(self) -> EditStep:
        if not self._redo_stack:
            raise NativeEditRefusal("NOTHING_TO_REDO", "There are no undone edits to redo.")
        step = self._redo_stack.pop()
        self._undo_stack.append(step)
        return step

    def finalize_and_publish(
        self,
        output_path: str,
        *,
        actor: str = "user",
        who: str | None = None,
    ) -> dict[str, Any]:
        """Record LedgerPDF edit provenance + evidence revisions and publish atomically to a new PDF."""
        if self.source_path:
            require_current_snapshot(self.source_path, self.source_sha256)

        final_bytes = self.current_bytes
        edited_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        last_step = self._undo_stack[-1] if self._undo_stack else None

        with pikepdf.open(BytesIO(final_bytes)) as pdf:
            saved = session_store.read_session(pdf)
            affected_pages = sorted({step.page_index for step in self._undo_stack})
            if saved.get("found") and saved.get("payload_intact"):
                page_ids = saved.get("page_ids") or []
                for p_idx in affected_pages:
                    if 0 <= p_idx < len(page_ids):
                        revs = next_evidence_revisions(
                            pdf,
                            page_ids[p_idx],
                            self.source_sha256,
                            last_step.op_kind if last_step else "native_edit",
                            edited_at,
                        )
                        write_edit_provenance(
                            pdf,
                            {
                                "parentSha256": self.source_sha256,
                                "pageIndex": p_idx,
                                "targetId": last_step.op_kind if last_step else "native_edit",
                                "before": str(last_step.metadata.get("beforeText", ""))[:120] if last_step else "",
                                "after": str(last_step.metadata.get("afterText", ""))[:120] if last_step else "",
                                "actor": actor,
                                **({"who": who} if who else {}),
                                "editedAt": edited_at,
                                "pageId": page_ids[p_idx],
                                "evidenceRevisions": revs,
                            },
                        )
            else:
                write_edit_provenance(
                    pdf,
                    {
                        "parentSha256": self.source_sha256,
                        "pageIndex": last_step.page_index if last_step else 0,
                        "targetId": last_step.op_kind if last_step else "native_edit",
                        "before": str(last_step.metadata.get("beforeText", ""))[:120] if last_step else "",
                        "after": str(last_step.metadata.get("afterText", ""))[:120] if last_step else "",
                        "actor": actor,
                        **({"who": who} if who else {}),
                        "editedAt": edited_at,
                    },
                )
            out_buf = BytesIO()
            pdf.save(out_buf)
            published_bytes = out_buf.getvalue()

        def before_pub() -> None:
            if self.source_path:
                require_current_snapshot(self.source_path, self.source_sha256)

        dest = publish_new_pdf(output_path, published_bytes, before_publish=before_pub)
        return {
            "output": dest,
            "outputSha256": sha256(published_bytes).hexdigest(),
            "parentSha256": self.source_sha256,
            "stepsApplied": len(self._undo_stack),
        }
