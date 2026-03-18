"""
Gate 7: Kill Switch and Circuit Breaker
─────────────────────────────────────────────────────────────────────────────
Build this FIRST in Phase 2 — before any other guardrail work.
You need a stop button before you have anything that moves.

Provides:
  - Global kill switch (halt all sessions in < 60 seconds)
  - Per-domain scoped pause
  - Automatic circuit breaker on metric thresholds
  - Dead-letter queue for failed sessions

Architecture note:
  The kill switch checks happen at two points in the pipeline:
  1. Before a session starts (orchestrator dequeues a task)
  2. Before any MR is created (Gate 5)
  If either check returns False, the session is queued to DLQ.
"""

import json
import logging
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)


class KillSwitchState(Enum):
    ACTIVE = "active"       # agent is running
    PAUSED = "paused"       # globally paused
    DOMAIN_PAUSED = "domain_paused"  # specific domain paused


@dataclass
class CircuitBreakerMetrics:
    domain: str
    veto_count: int
    total_sessions: int
    window_size: int
    veto_rate: float
    tripped: bool
    tripped_at: Optional[str] = None


class KillSwitch:
    """
    Gate 7: Global and scoped kill switch.

    Backed by Redis by default. The global key is:
        agent-scaffold:kill_switch:global  →  "active" | "paused"

    Domain-scoped keys:
        agent-scaffold:pause:domain:{domain_id}  →  "1" (present = paused)

    TODO: replace the in-memory stub with your Redis client.
    """

    GLOBAL_KEY = "agent-scaffold:kill_switch:global"
    DOMAIN_PREFIX = "agent-scaffold:pause:domain:"

    def __init__(self, redis_client=None):
        # TODO: inject your Redis client here
        # self._redis = redis_client
        # For now, use in-memory state so the skeleton runs without Redis
        self._memory_state = {"global": "active", "domains": {}}
        self._redis = redis_client

    def _get(self, key: str) -> Optional[str]:
        if self._redis:
            return self._redis.get(key)
        # in-memory fallback
        if key == self.GLOBAL_KEY:
            return self._memory_state["global"]
        domain = key.replace(self.DOMAIN_PREFIX, "")
        return "1" if self._memory_state["domains"].get(domain) else None

    def _set(self, key: str, value: str, ex: int = None) -> None:
        if self._redis:
            self._redis.set(key, value, ex=ex)
            return
        # in-memory fallback
        if key == self.GLOBAL_KEY:
            self._memory_state["global"] = value
        else:
            domain = key.replace(self.DOMAIN_PREFIX, "")
            self._memory_state["domains"][domain] = value

    def _delete(self, key: str) -> None:
        if self._redis:
            self._redis.delete(key)
            return
        domain = key.replace(self.DOMAIN_PREFIX, "")
        self._memory_state["domains"].pop(domain, None)

    # ── Global switch ─────────────────────────────────────────────────────

    def is_globally_active(self) -> bool:
        """Returns True only if the global kill switch is in the ACTIVE state."""
        state = self._get(self.GLOBAL_KEY)
        return state == "active" or state is None  # default to active if key missing

    def pause_global(self, reason: str = "") -> None:
        """
        Activate the global kill switch.
        All new sessions will be refused. In-flight sessions complete their
        current iteration but do not submit MRs.
        """
        self._set(self.GLOBAL_KEY, "paused")
        logger.critical(
            "KILL SWITCH ACTIVATED — global pause engaged. Reason: %s",
            reason or "(no reason given)",
        )

    def resume_global(self, reason: str = "") -> None:
        """Deactivate the global kill switch."""
        self._set(self.GLOBAL_KEY, "active")
        logger.warning("Kill switch deactivated — global resume. Reason: %s", reason or "(none)")

    # ── Domain-scoped switch ──────────────────────────────────────────────

    def is_domain_active(self, domain: str) -> bool:
        """
        Returns True if the given domain is NOT paused.
        A domain is paused if either the global switch is paused OR a
        domain-specific pause key is set.
        """
        if not self.is_globally_active():
            return False
        key = f"{self.DOMAIN_PREFIX}{domain}"
        return self._get(key) is None

    def pause_domain(self, domain: str, reason: str = "") -> None:
        """Pause all sessions for a specific domain without affecting others."""
        key = f"{self.DOMAIN_PREFIX}{domain}"
        self._set(key, "1")
        logger.warning("Domain paused: %s. Reason: %s", domain, reason or "(none)")

    def resume_domain(self, domain: str) -> None:
        """Resume a paused domain."""
        key = f"{self.DOMAIN_PREFIX}{domain}"
        self._delete(key)
        logger.info("Domain resumed: %s", domain)

    # ── Pre-session check (Gate 7 entry point) ────────────────────────────

    def check_or_raise(self, domain: str, session_id: str) -> None:
        """
        Call this before starting any session.
        Raises KillSwitchTripped if the global or domain kill switch is active.
        """
        if not self.is_globally_active():
            raise KillSwitchTripped(f"[{session_id}] Global kill switch is active. Session refused.")
        if not self.is_domain_active(domain):
            raise KillSwitchTripped(f"[{session_id}] Domain '{domain}' is paused. Session refused.")


class CircuitBreaker:
    """
    Gate 7: Automatic circuit breaker.

    Monitors judge veto rate per domain. When veto_rate > threshold
    over the last N sessions, automatically pauses the domain.

    TODO: replace the in-memory metrics store with your chosen backend
    (Redis sorted sets, Postgres, InfluxDB, etc.)
    """

    def __init__(
        self,
        kill_switch: KillSwitch,
        veto_rate_threshold: float = 0.40,
        window_size: int = 10,
    ):
        self._kill_switch = kill_switch
        self._threshold = veto_rate_threshold
        self._window = window_size
        # TODO: replace with persistent store
        self._domain_history: dict[str, list[bool]] = {}  # True = vetoed

    def record_session_outcome(self, domain: str, was_vetoed: bool) -> None:
        """
        Record the judge outcome for a session.
        Automatically trips the circuit breaker if the veto rate exceeds threshold.
        """
        if domain not in self._domain_history:
            self._domain_history[domain] = []

        history = self._domain_history[domain]
        history.append(was_vetoed)

        # Keep only the last N sessions
        if len(history) > self._window:
            self._domain_history[domain] = history[-self._window :]

        metrics = self.get_metrics(domain)
        if metrics.tripped:
            logger.warning(
                "Circuit breaker tripped for domain '%s': veto rate %.0f%% over last %d sessions",
                domain,
                metrics.veto_rate * 100,
                self._window,
            )
            self._kill_switch.pause_domain(
                domain,
                reason=f"Circuit breaker: veto rate {metrics.veto_rate:.0%} exceeds {self._threshold:.0%} threshold",
            )

    def get_metrics(self, domain: str) -> CircuitBreakerMetrics:
        history = self._domain_history.get(domain, [])
        if not history:
            return CircuitBreakerMetrics(
                domain=domain, veto_count=0, total_sessions=0,
                window_size=self._window, veto_rate=0.0, tripped=False,
            )
        veto_count = sum(history)
        veto_rate = veto_count / len(history)
        tripped = veto_rate > self._threshold and len(history) >= self._window
        return CircuitBreakerMetrics(
            domain=domain,
            veto_count=veto_count,
            total_sessions=len(history),
            window_size=self._window,
            veto_rate=veto_rate,
            tripped=tripped,
            tripped_at=datetime.now(timezone.utc).isoformat() if tripped else None,
        )


class DeadLetterQueue:
    """
    Gate 7: Dead-letter queue for failed sessions.

    Failed sessions are stored here with their full context for human review.
    A notification is sent (Slack/email/PagerDuty) when a session lands in DLQ.

    TODO: replace the in-memory store with your chosen backend (Redis list, SQS, etc.)
    TODO: implement _notify() with your notification provider.
    """

    def __init__(self):
        # TODO: replace with persistent queue
        self._queue: list[dict] = []

    def push(
        self,
        session_id: str,
        domain: str,
        task: dict,
        failure_reason: str,
        context: dict = None,
    ) -> None:
        entry = {
            "session_id": session_id,
            "domain": domain,
            "task": task,
            "failure_reason": failure_reason,
            "context": context or {},
            "queued_at": datetime.now(timezone.utc).isoformat(),
            "acknowledged": False,
        }
        self._queue.append(entry)
        logger.error(
            "Session %s → DLQ. Reason: %s", session_id, failure_reason
        )
        self._notify(entry)

    def _notify(self, entry: dict) -> None:
        """
        TODO: send a notification to your on-call channel.

        Example (Slack):
            requests.post(SLACK_WEBHOOK_URL, json={
                "text": f":x: Agent session {entry['session_id']} failed\n"
                        f"Domain: {entry['domain']}\n"
                        f"Reason: {entry['failure_reason']}"
            })
        """
        logger.warning(
            "DLQ notification: session=%s domain=%s reason=%s",
            entry["session_id"], entry["domain"], entry["failure_reason"],
        )

    def acknowledge(self, session_id: str) -> bool:
        for entry in self._queue:
            if entry["session_id"] == session_id and not entry["acknowledged"]:
                entry["acknowledged"] = True
                return True
        return False

    def list_unacknowledged(self) -> list[dict]:
        return [e for e in self._queue if not e["acknowledged"]]

    def size(self) -> int:
        return len(self._queue)


class KillSwitchTripped(Exception):
    """Raised when a session is refused due to kill switch or circuit breaker."""
    pass
