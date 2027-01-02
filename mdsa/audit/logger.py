"""
Append-only audit log with hash-chain integrity markers.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from mdsa.core.config import get_data_dir


# Serialises "read last hash, then append" for every logger in this process.
# Separate processes should each use their own log file.
_WRITE_LOCK = threading.Lock()
_TAIL_BLOCK = 8192


def describe_query(query: str) -> Dict[str, Any]:
    """
    Describe a query for the audit log without storing its text.

    Queries can contain personal or health data, so only the length is kept
    unless MDSA_AUDIT_QUERY_TEXT=1 opts in to a 120-character preview.
    """
    details: Dict[str, Any] = {"query_length": len(query)}
    if os.getenv("MDSA_AUDIT_QUERY_TEXT", "").lower() in {"1", "true", "yes"}:
        details["query_preview"] = query[:120]
    return details


@dataclass
class AuditEvent:
    """Immutable audit event."""

    event_id: str
    timestamp: str
    actor: str
    action: str
    resource: str
    outcome: str
    details: Dict[str, Any] = field(default_factory=dict)
    previous_hash: str = ""
    event_hash: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AuditLogger:
    """Append-only JSONL audit writer with hash chaining."""

    def __init__(self, log_path: Optional[Path] = None) -> None:
        base_dir = Path(log_path).parent if log_path else get_data_dir() / "audit"
        file_path = Path(log_path) if log_path else base_dir / "events.jsonl"
        base_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = file_path

    def log(
        self,
        *,
        actor: str,
        action: str,
        resource: str,
        outcome: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> AuditEvent:
        with _WRITE_LOCK:
            event = AuditEvent(
                event_id=str(uuid.uuid4()),
                timestamp=datetime.now(timezone.utc).isoformat(),
                actor=actor,
                action=action,
                resource=resource,
                outcome=outcome,
                details=details or {},
                previous_hash=self._last_hash(),
            )
            event.event_hash = self._compute_hash(event)
            self._append(event)
        return event

    def verify_chain(self) -> bool:
        previous_hash = ""
        for event in self.iter_events():
            if event.previous_hash != previous_hash:
                return False
            if self._compute_hash(event) != event.event_hash:
                return False
            previous_hash = event.event_hash
        return True

    def iter_events(self) -> Iterable[AuditEvent]:
        if not self.log_path.exists():
            return []
        events = []
        with self.log_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    # Keep audit stream readable even if a partial/corrupt line exists.
                    continue
                events.append(AuditEvent(**payload))
        return events

    def _append(self, event: AuditEvent) -> None:
        payload = event.to_dict()
        with self.log_path.open("ab+") as handle:
            # Do not join onto a line left unfinished by an interrupted write.
            if handle.seek(0, os.SEEK_END):
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    handle.write(b"\n")
            handle.write(json.dumps(payload, ensure_ascii=True).encode("ascii") + b"\n")

    def _last_hash(self) -> str:
        """Return the hash of the last readable event, reading only the file's tail."""
        if not self.log_path.exists():
            return ""
        with self.log_path.open("rb") as handle:
            position = handle.seek(0, os.SEEK_END)
            tail = b""
            while position > 0:
                step = min(position, _TAIL_BLOCK)
                position -= step
                handle.seek(position)
                tail = handle.read(step) + tail
                lines = tail.split(b"\n")
                # Unless at the start of the file, the first piece may be cut off.
                for line in reversed(lines if position == 0 else lines[1:]):
                    try:
                        return json.loads(line)["event_hash"]
                    except (ValueError, KeyError, TypeError):
                        continue
        return ""

    @staticmethod
    def _compute_hash(event: AuditEvent) -> str:
        data = {
            "event_id": event.event_id,
            "timestamp": event.timestamp,
            "actor": event.actor,
            "action": event.action,
            "resource": event.resource,
            "outcome": event.outcome,
            "details": event.details,
            "previous_hash": event.previous_hash,
        }
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
