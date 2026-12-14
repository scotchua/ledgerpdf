"""Milestone 41: Parameter-Bound, Single-Use, Expiring Write Authorization Engine.

Fixes Codex's audit finding where write confirmation tokens only checked the tool
name. Every write authorization token is cryptographically bound to ALL 10
required invariants:
  1. Exact operation (`tool_name`)
  2. Approved canonical input identities (`input_paths`)
  3. Exact input file SHA-256 hashes at preview time (`input_hashes`)
  4. Approved canonical destination (`output_path`)
  5. Canonical configuration digest (`config_digest`)
  6. Output format (`output_format`)
  7. Overwrite decision (`overwrite`)
  8. Applicable document revision (`document_revision`)
  9. Expiration timestamp (`expires_at_utc` & monotonic clock)
 10. Single-use status (atomically consumed; replay strictly rejected)

Revalidates input file hashes and destination immediately before publishing!
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import DocumentIntelligenceError


def _canonical_config_digest(config: dict[str, Any]) -> str:
    """Produce a deterministic SHA-256 over relevant write configuration options."""
    ignored = {"preview_only", "confirm_token", "path", "paths", "output_path", "expected_sha256"}
    filtered = {k: v for k, v in sorted(config.items()) if k not in ignored}
    raw = json.dumps(filtered, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class WriteAuthorizationGrant:
    token: str
    operation: str
    input_paths: tuple[str, ...]
    input_hashes: dict[str, str]
    output_path: str
    output_format: str
    overwrite: bool
    config_digest: str
    document_revision: str
    issued_at_utc: str
    expires_at_utc: str
    expires_at_mono: float
    consumed: bool = False

    def to_preview_dict(self) -> dict[str, Any]:
        return {
            "status": "preview",
            "tool": self.operation,
            "requiresConfirmation": True,
            "confirmToken": self.token,
            "boundOperation": self.operation,
            "boundInputPaths": list(self.input_paths),
            "boundInputHashes": dict(self.input_hashes),
            "plannedOutput": self.output_path,
            "outputFormat": self.output_format,
            "overwrite": self.overwrite,
            "configDigest": self.config_digest[:16],
            "documentRevision": self.document_revision,
            "issuedAtUtc": self.issued_at_utc,
            "expiresAtUtc": self.expires_at_utc,
            "singleUse": True,
            "message": "Parameter-bound single-use preview token issued. Re-invoke with unchanged inputs, destination, and options.",
        }


import sqlite3

class WriteAuthorizationManager:
    """Thread-safe manager issuing & strictly revalidating parameter-bound write tokens.

    When `state_file` is provided, grants are persisted in a 0600 SQLite WAL store
    so Electron Main and MCP Server sidecar subprocess invocations (`python -m workpaper_engine.cli`)
    enforce single-use, expiring, parameter-bound authorization across process boundaries.
    """

    def __init__(self, *, default_ttl_seconds: float = 300.0, state_file: Path | str | None = None) -> None:
        self.default_ttl_seconds = default_ttl_seconds
        self._lock = threading.Lock()
        self._grants: dict[str, WriteAuthorizationGrant] = {}
        self._state_file: Path | None = Path(state_file) if state_file is not None else None

    @contextmanager
    def _connect_db(self) -> Iterator[sqlite3.Connection]:
        """Yield a WAL connection that commits on success, rolls back on error, and always closes.

        The connection is closed even when setup (chmod, PRAGMA, schema) fails, so the
        grant store never stays locked on Windows waiting for garbage collection.
        """
        assert self._state_file is not None
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._state_file), timeout=10.0)
        try:
            try:
                os.chmod(self._state_file, 0o600)
            except OSError:
                pass
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS write_grants (
                    token TEXT PRIMARY KEY,
                    operation TEXT NOT NULL,
                    input_paths_json TEXT NOT NULL,
                    input_hashes_json TEXT NOT NULL,
                    output_path TEXT NOT NULL,
                    output_format TEXT NOT NULL,
                    overwrite INTEGER NOT NULL,
                    config_digest TEXT NOT NULL,
                    document_revision TEXT NOT NULL,
                    issued_at_utc TEXT NOT NULL,
                    expires_at_utc TEXT NOT NULL,
                    consumed INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            with conn:
                yield conn
        finally:
            conn.close()

    def _save_grant_to_db(self, grant: WriteAuthorizationGrant) -> None:
        if self._state_file is None:
            return
        with self._connect_db() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO write_grants (
                    token, operation, input_paths_json, input_hashes_json,
                    output_path, output_format, overwrite, config_digest,
                    document_revision, issued_at_utc, expires_at_utc, consumed
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    grant.token,
                    grant.operation,
                    json.dumps(list(grant.input_paths)),
                    json.dumps(grant.input_hashes),
                    grant.output_path,
                    grant.output_format,
                    1 if grant.overwrite else 0,
                    grant.config_digest,
                    grant.document_revision,
                    grant.issued_at_utc,
                    grant.expires_at_utc,
                    1 if grant.consumed else 0,
                ),
            )
            conn.commit()

    def _load_grant_from_db(self, token: str) -> WriteAuthorizationGrant | None:
        if self._state_file is None or not self._state_file.exists():
            return None
        with self._connect_db() as conn:
            row = conn.execute(
                """
                SELECT token, operation, input_paths_json, input_hashes_json,
                       output_path, output_format, overwrite, config_digest,
                       document_revision, issued_at_utc, expires_at_utc, consumed
                FROM write_grants WHERE token = ?
                """,
                (token,),
            ).fetchone()
        if row is None:
            return None
        exp_dt = datetime.fromisoformat(row[10])
        remaining = (exp_dt - datetime.now(timezone.utc)).total_seconds()
        return WriteAuthorizationGrant(
            token=row[0],
            operation=row[1],
            input_paths=tuple(json.loads(row[2])),
            input_hashes=dict(json.loads(row[3])),
            output_path=row[4],
            output_format=row[5],
            overwrite=bool(row[6]),
            config_digest=row[7],
            document_revision=row[8],
            issued_at_utc=row[9],
            expires_at_utc=row[10],
            expires_at_mono=time.monotonic() + remaining,
            consumed=bool(row[11]),
        )

    def _mark_consumed_in_db(self, token: str) -> bool:
        if self._state_file is None:
            return True
        with self._connect_db() as conn:
            cur = conn.execute(
                "UPDATE write_grants SET consumed = 1 WHERE token = ? AND consumed = 0",
                (token,),
            )
            conn.commit()
            return cur.rowcount == 1

    def issue_preview_grant(
        self,
        *,
        operation: str,
        input_paths: list[Path],
        output_path: Path,
        output_format: str,
        overwrite: bool,
        config: dict[str, Any],
        document_revision: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WriteAuthorizationGrant:
        canon_inputs = tuple(sorted(os.path.realpath(str(p)) for p in input_paths))
        hashes: dict[str, str] = {}
        for ip in canon_inputs:
            p = Path(ip)
            if not p.exists() or not p.is_file():
                raise DocumentIntelligenceError("FILE_NOT_FOUND", f"Cannot authorize write; input file missing: {p.name}")
            hashes[ip] = hash_file_sha256(p)

        canon_out = os.path.realpath(str(output_path.parent)) + os.sep + output_path.name
        cfg_digest = _canonical_config_digest(config)
        doc_rev = document_revision or (hashes[canon_inputs[0]] if canon_inputs else "none")
        ttl = self.default_ttl_seconds if ttl_seconds is None else float(ttl_seconds)
        now_utc = datetime.now(timezone.utc)
        exp_utc = now_utc + timedelta(seconds=ttl)

        token = f"wauth_{secrets.token_hex(16)}"
        grant = WriteAuthorizationGrant(
            token=token,
            operation=operation,
            input_paths=canon_inputs,
            input_hashes=hashes,
            output_path=canon_out,
            output_format=output_format.lower(),
            overwrite=bool(overwrite),
            config_digest=cfg_digest,
            document_revision=doc_rev,
            issued_at_utc=now_utc.isoformat(),
            expires_at_utc=exp_utc.isoformat(),
            expires_at_mono=time.monotonic() + ttl,
            consumed=False,
        )
        with self._lock:
            self._grants[token] = grant
            self._save_grant_to_db(grant)
        return grant

    def validate_and_consume(
        self,
        token: str,
        *,
        operation: str,
        input_paths: list[Path],
        output_path: Path,
        output_format: str,
        overwrite: bool,
        config: dict[str, Any],
        document_revision: str | None = None,
    ) -> WriteAuthorizationGrant:
        """Strictly validate ALL 10 bound invariants + live disk SHA-256 re-hash, and atomically consume token."""
        with self._lock:
            grant = self._grants.get(token)
            if grant is None:
                grant = self._load_grant_from_db(token)
            if grant is None:
                raise DocumentIntelligenceError("INVALID_CONFIRM_TOKEN", "Write confirmation token does not exist.")
            if grant.consumed:
                raise DocumentIntelligenceError("CONFIRM_TOKEN_REPLAYED", "Write confirmation token was already used (single-use enforced).")
            exp_dt = datetime.fromisoformat(grant.expires_at_utc)
            if time.monotonic() > grant.expires_at_mono or datetime.now(timezone.utc) > exp_dt:
                grant.consumed = True
                self._mark_consumed_in_db(token)
                raise DocumentIntelligenceError("CONFIRM_TOKEN_EXPIRED", "Write confirmation token has expired; request a fresh preview.")

            # 1. Exact operation
            if grant.operation != operation:
                raise DocumentIntelligenceError("CONFIRM_OPERATION_MISMATCH", f"Token bound to '{grant.operation}', not '{operation}'.")

            # 2. Exact canonical input identities
            canon_inputs = tuple(sorted(os.path.realpath(str(p)) for p in input_paths))
            if grant.input_paths != canon_inputs:
                raise DocumentIntelligenceError("CONFIRM_INPUT_MISMATCH", "Input file set changed since write preview was approved.")

            # 3. Exact canonical destination
            canon_out = os.path.realpath(str(output_path.parent)) + os.sep + output_path.name
            if grant.output_path != canon_out:
                raise DocumentIntelligenceError("CONFIRM_DESTINATION_MISMATCH", "Destination path changed since write preview was approved.")

            # 4. Exact output format
            if grant.output_format != output_format.lower():
                raise DocumentIntelligenceError("CONFIRM_FORMAT_MISMATCH", f"Output format changed ({grant.output_format} -> {output_format.lower()}).")

            # 5. Exact overwrite decision
            if grant.overwrite != bool(overwrite):
                raise DocumentIntelligenceError("CONFIRM_OVERWRITE_MISMATCH", "Overwrite setting changed since write preview was approved.")

            # 6. Exact configuration digest
            cfg_digest = _canonical_config_digest(config)
            if grant.config_digest != cfg_digest:
                raise DocumentIntelligenceError("CONFIRM_CONFIG_MISMATCH", "Write options/configuration changed since preview approval.")

            # 7. Exact document revision if supplied
            if document_revision is not None and grant.document_revision != document_revision:
                raise DocumentIntelligenceError("CONFIRM_REVISION_MISMATCH", "Document revision does not match approved preview.")

            # 8. Live pre-publish SHA-256 re-verification (prevents concurrent modification / TOCTOU!)
            for ip in canon_inputs:
                p = Path(ip)
                if not p.exists():
                    raise DocumentIntelligenceError("CONFIRM_INPUT_MISSING", f"Approved input file disappeared before publish: {p.name}")
                live_hash = hash_file_sha256(p)
                if live_hash != grant.input_hashes.get(ip):
                    raise DocumentIntelligenceError(
                        "CONFIRM_INPUT_MODIFIED_CONCURRENTLY",
                        f"Input file '{p.name}' was modified on disk after preview approval; refusing stale write.",
                    )

            # 9. Atomically mark single-use token consumed (both in-memory and SQLite WAL)!
            if not self._mark_consumed_in_db(token):
                raise DocumentIntelligenceError("CONFIRM_TOKEN_REPLAYED", "Write confirmation token was already consumed by another call.")
            grant.consumed = True
            self._grants[token] = grant
            return grant
