"""
Gate 6: Audit and Traceability
─────────────────────────────────────────────────────────────────────────────
Every session produces an immutable, append-only log.
A single session_id threads through all events: task, tool calls, LLM I/O,
diff validation, judge verdict, MR creation.

The audit log is write-only from the agent's perspective.
No delete, no update, no read-back during the session.

Log entry types:
  SESSION_START   — task received, baseline captured
  TOOL_CALL       — every read_file, edit_file, search_code call
  LLM_EXCHANGE    — every prompt + response pair (truncated if needed)
  VERIFY_RESULT   — output of verify() at each iteration
  DIFF_VALIDATION — Gate 3 result
  JUDGE_VERDICT   — Gate 4 result (stored permanently, even if MR is deleted)
  MR_CREATED      — Gate 5: MR URL + metadata
  SESSION_END     — outcome, duration, files changed
  SESSION_ERROR   — any unhandled exception or kill-switch activation
"""

import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class AuditEvent:
    session_id: str
    event_type: str
    timestamp: str
    data: dict
    sequence: int   # monotonically increasing per session

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "sequence": self.sequence,
            "data": self.data,
        }


class AuditLog:
    """
    Gate 6: Immutable append-only session audit log.

    Default backend: newline-delimited JSON files under ./logs/sessions/.
    Each session gets its own file: {session_id}.jsonl

    TODO: replace the file backend with your production backend
    (S3, Postgres append-only table, Kafka, etc.) by implementing
    the _write() method.
    """

    def __init__(self, log_dir: Path = Path("./logs/sessions"), session_id: str = ""):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self._sequence = 0
        self._log_file: Optional[Path] = None
        if session_id:
            self._log_file = self.log_dir / f"{session_id}.jsonl"

    def attach_session(self, session_id: str) -> None:
        """Attach this log to a specific session."""
        self.session_id = session_id
        self._log_file = self.log_dir / f"{session_id}.jsonl"
        self._sequence = 0

    # ── Event writers ─────────────────────────────────────────────────────

    def log_session_start(self, task: dict, baseline: dict) -> None:
        self._append("SESSION_START", {
            "task_hash": _hash_dict(task),
            "task_type": task.get("task_type"),
            "repo": task.get("repo"),
            "created_by": task.get("created_by"),
            "baseline": baseline,
        })

    def log_tool_call(self, tool: str, inputs: dict, result: dict) -> None:
        # Never log file content — only path and outcome
        safe_inputs = {k: v for k, v in inputs.items() if k != "content"}
        safe_result = {k: v for k, v in result.items() if k not in ("content",)}
        self._append("TOOL_CALL", {
            "tool": tool,
            "inputs": safe_inputs,
            "result_success": result.get("success", True),
            "masked_fields": result.get("masked_fields", []),
        })

    def log_llm_exchange(
        self, prompt_summary: str, response_summary: str, iteration: int
    ) -> None:
        """
        Log summaries of LLM exchanges — not full prompts (token cost + PII risk).
        Store full prompts only if required by your compliance requirements.
        """
        self._append("LLM_EXCHANGE", {
            "iteration": iteration,
            "prompt_summary": prompt_summary[:500],
            "response_summary": response_summary[:500],
        })

    def log_verify_result(self, result: dict, iteration: int) -> None:
        self._append("VERIFY_RESULT", {"iteration": iteration, "result": result})

    def log_diff_validation(self, result: dict) -> None:
        self._append("DIFF_VALIDATION", result)

    def log_judge_verdict(self, verdict: dict) -> None:
        """
        The judge verdict is stored permanently.
        It survives even if the MR is later deleted.
        """
        self._append("JUDGE_VERDICT", verdict)

    def log_mr_created(self, mr_url: str, mr_iid: str, labels: list[str]) -> None:
        self._append("MR_CREATED", {
            "mr_url": mr_url,
            "mr_iid": mr_iid,
            "labels": labels,
        })

    def log_session_end(
        self,
        outcome: str,  # "success" | "failed" | "killed" | "dlq"
        duration_ms: int,
        files_changed: list[str],
    ) -> None:
        self._append("SESSION_END", {
            "outcome": outcome,
            "duration_ms": duration_ms,
            "files_changed": files_changed,
        })

    def log_error(self, error: str, context: dict = None) -> None:
        self._append("SESSION_ERROR", {
            "error": error,
            "context": context or {},
        })

    # ── Internal ──────────────────────────────────────────────────────────

    def _append(self, event_type: str, data: dict) -> None:
        self._sequence += 1
        event = AuditEvent(
            session_id=self.session_id,
            event_type=event_type,
            timestamp=datetime.now(timezone.utc).isoformat(),
            data=data,
            sequence=self._sequence,
        )
        self._write(event)

    def _write(self, event: AuditEvent) -> None:
        """
        Write an event to the audit log backend.

        Default: append to a JSONL file.
        TODO: replace with your production backend.

        Example for S3:
            s3.put_object(
                Bucket=AUDIT_BUCKET,
                Key=f"sessions/{self.session_id}/{event.sequence:04d}_{event.event_type}.json",
                Body=json.dumps(event.to_dict()),
            )
        """
        if not self._log_file:
            logger.warning("AuditLog: no session attached — event dropped: %s", event.event_type)
            return
        try:
            with open(self._log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(event.to_dict()) + "\n")
        except OSError as e:
            # Audit failures should not crash the session, but must be visible
            logger.critical("AUDIT LOG WRITE FAILED for session %s: %s", self.session_id, e)


def _hash_dict(d: dict) -> str:
    """Deterministic hash of a dict for audit comparison."""
    return hashlib.sha256(
        json.dumps(d, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
