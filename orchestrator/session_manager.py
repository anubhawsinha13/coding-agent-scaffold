"""
Orchestrator: Session Manager
─────────────────────────────────────────────────────────────────────────────
Manages the lifecycle of a single agent session:
  1. Gate 0: Validate task before anything starts
  2. Gate 7: Check kill switch
  3. Clone repo into isolated workspace
  4. Inject session_id
  5. Run agent loop
  6. Gate 3: Validate diff
  7. Gate 4: Run judge
  8. Gate 5: Create MR (orchestrator-controlled, not agent)
  9. Gate 6: Write audit log throughout
  10. Gate 7: Route to DLQ on failure
"""

import logging
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional

from guardrails.gate7_kill_switch import DeadLetterQueue, KillSwitch, KillSwitchTripped
from guardrails.gate3_diff_validator import DiffValidator, DiffStats
from guardrails.gate4_judge import LLMJudge, Verdict
from guardrails.gate6_audit import AuditLog

logger = logging.getLogger(__name__)


class SessionOutcome:
    SUCCESS = "success"
    DIFF_VALIDATION_FAILED = "diff_validation_failed"
    JUDGE_VETOED = "judge_vetoed"
    JUDGE_REVIEW = "judge_review"       # routed to human review queue
    VERIFY_FAILED = "verify_failed"
    KILL_SWITCH = "kill_switch"
    ERROR = "error"


class SessionManager:
    """
    Orchestrates a single agent session from task receipt to MR creation.
    The agent is invoked inside the session — it does not control the session.

    All gates are wired here. The agent only has access to its constrained tools.
    """

    def __init__(
        self,
        kill_switch: KillSwitch,
        dlq: DeadLetterQueue,
        diff_validator: DiffValidator,
        judge: LLMJudge,
        audit_log: AuditLog,
        workspace_base: Path = Path("/tmp/agent-scaffold"),
        max_files_per_session: int = 5,
    ):
        self.kill_switch = kill_switch
        self.dlq = dlq
        self.diff_validator = diff_validator
        self.judge = judge
        self.audit = audit_log
        self.workspace_base = workspace_base
        self.max_files_per_session = max_files_per_session

    def run(self, task: dict) -> dict:
        """
        Execute a full agent session for the given task.

        Returns a session result dict with outcome, session_id, and relevant details.
        """
        session_id = f"agent-scaffold-{uuid.uuid4().hex[:12]}"
        domain = task.get("repo", "unknown")
        start_ms = int(time.monotonic() * 1000)

        self.audit.attach_session(session_id)
        logger.info("[%s] Session starting for task: %s / repo: %s", session_id, task.get("task_id"), domain)

        workspace: Optional[Path] = None

        try:
            # ── Gate 7: Kill switch check ─────────────────────────────────
            self.kill_switch.check_or_raise(domain, session_id)

            # ── Gate 0: Task validation ───────────────────────────────────
            baseline = self._capture_baseline(task)
            self.audit.log_session_start(task, baseline)

            # ── Clone repo into isolated workspace ────────────────────────
            workspace = self._clone_repo(task["repo"], session_id)

            # ── Run agent ─────────────────────────────────────────────────
            agent_result = self._run_agent(task, workspace, session_id)

            if not agent_result["success"]:
                self._send_to_dlq(session_id, domain, task, agent_result.get("error", "Agent failed"))
                outcome = SessionOutcome.ERROR
                return self._build_result(session_id, outcome, start_ms, error=agent_result.get("error"))

            # ── Gate 3: Diff validation ───────────────────────────────────
            diff_result = self.diff_validator.validate(
                diff_text=agent_result["diff"],
                baseline_test_count=baseline.get("test_count", 0),
                post_change_test_count=agent_result.get("post_test_count", 0),
                baseline_coverage_pct=baseline.get("coverage_pct", 0.0),
                post_change_coverage_pct=agent_result.get("post_coverage_pct", 0.0),
                diff_stats=DiffStats(
                    files_changed=agent_result.get("files_changed", 0),
                    lines_added=agent_result.get("lines_added", 0),
                    lines_removed=agent_result.get("lines_removed", 0),
                    changed_files=agent_result.get("changed_files", []),
                ),
            )
            self.audit.log_diff_validation({"passed": diff_result.passed, "failures": diff_result.failures})

            if not diff_result.passed:
                logger.warning("[%s] Gate 3 failed: %s", session_id, diff_result.failures)
                self._send_to_dlq(session_id, domain, task, f"Diff validation failed: {diff_result.failures}")
                return self._build_result(session_id, SessionOutcome.DIFF_VALIDATION_FAILED, start_ms, failures=diff_result.failures)

            # ── Gate 4: LLM Judge ─────────────────────────────────────────
            verdict = self.judge.evaluate(
                task_description=task.get("context", ""),
                task_type=task.get("task_type", ""),
                diff=agent_result["diff"],
                verify_result=agent_result.get("verify_result", {}),
            )
            self.audit.log_judge_verdict(verdict.to_dict())

            if verdict.verdict == Verdict.VETO:
                logger.warning("[%s] Gate 4: Judge VETOED — %s", session_id, verdict.reasoning[:200])
                self._send_to_dlq(session_id, domain, task, f"Judge VETO: {verdict.reasoning[:200]}")
                return self._build_result(session_id, SessionOutcome.JUDGE_VETOED, start_ms, judge_verdict=verdict.to_dict())

            if verdict.needs_human_review:
                logger.info("[%s] Gate 4: Routing to human review (confidence=%d)", session_id, verdict.confidence)
                self._send_to_review_queue(session_id, task, agent_result["diff"], verdict)
                return self._build_result(session_id, SessionOutcome.JUDGE_REVIEW, start_ms, judge_verdict=verdict.to_dict())

            # ── Gate 5: Create MR (orchestrator-controlled) ───────────────
            mr_result = self._create_mr(task, agent_result["diff"], session_id, verdict)
            self.audit.log_mr_created(
                mr_url=mr_result.get("url", ""),
                mr_iid=mr_result.get("iid", ""),
                labels=mr_result.get("labels", []),
            )

            outcome = SessionOutcome.SUCCESS
            files_changed = agent_result.get("changed_files", [])
            self.audit.log_session_end(outcome, int(time.monotonic() * 1000) - start_ms, files_changed)
            return self._build_result(session_id, outcome, start_ms, mr=mr_result)

        except KillSwitchTripped as e:
            logger.warning("[%s] Kill switch: %s", session_id, e)
            self.audit.log_error(str(e), {"type": "kill_switch"})
            self.audit.log_session_end(SessionOutcome.KILL_SWITCH, int(time.monotonic() * 1000) - start_ms, [])
            return self._build_result(session_id, SessionOutcome.KILL_SWITCH, start_ms, error=str(e))

        except Exception as e:
            logger.exception("[%s] Unhandled session error", session_id)
            self.audit.log_error(str(e))
            self._send_to_dlq(session_id, domain, task, f"Unhandled error: {e}")
            self.audit.log_session_end(SessionOutcome.ERROR, int(time.monotonic() * 1000) - start_ms, [])
            return self._build_result(session_id, SessionOutcome.ERROR, start_ms, error=str(e))

        finally:
            if workspace and workspace.exists():
                shutil.rmtree(workspace, ignore_errors=True)

    # ── Stub implementations (TODO: fill these in) ────────────────────────

    def _capture_baseline(self, task: dict) -> dict:
        """
        Gate 0: Capture baseline state before agent starts.
        TODO: implement git rev-parse HEAD, test count, coverage baseline.

        Returns: {"git_sha": str, "test_count": int, "coverage_pct": float}
        """
        return {"git_sha": "unknown", "test_count": 0, "coverage_pct": 0.0}

    def _clone_repo(self, repo: str, session_id: str) -> Path:
        """
        Clone the repo into an isolated temp directory.
        TODO: implement git clone using your credential manager.

        Example:
            workspace = Path(tempfile.mkdtemp(prefix=f"agent-scaffold-{session_id}-"))
            subprocess.run(["git", "clone", repo_url, str(workspace)], check=True)
            return workspace
        """
        workspace = Path(tempfile.mkdtemp(prefix=f"agent-scaffold-{session_id}-"))
        logger.info("[%s] Workspace: %s (stub — implement _clone_repo)", session_id, workspace)
        return workspace

    def _run_agent(self, task: dict, workspace: Path, session_id: str) -> dict:
        """
        Invoke the agent loop for this task.
        TODO: wire up agent/agent.py here.

        Returns: {
            "success": bool,
            "diff": str,
            "verify_result": dict,
            "post_test_count": int,
            "post_coverage_pct": float,
            "files_changed": int,
            "lines_added": int,
            "lines_removed": int,
            "changed_files": list[str],
            "error": str (on failure),
        }
        """
        raise NotImplementedError("Implement _run_agent() — wire up agent/agent.py")

    def _create_mr(self, task: dict, diff: str, session_id: str, verdict) -> dict:
        """
        Gate 5: Create MR via your Git platform API.
        The orchestrator controls all MR metadata — not the agent.
        TODO: implement via GitLab / GitHub API.

        Returns: {"url": str, "iid": str, "labels": list[str]}
        """
        raise NotImplementedError("Implement _create_mr() — use your Git platform API")

    def _send_to_dlq(self, session_id: str, domain: str, task: dict, reason: str) -> None:
        self.dlq.push(session_id=session_id, domain=domain, task=task, failure_reason=reason)

    def _send_to_review_queue(self, session_id: str, task: dict, diff: str, verdict) -> None:
        """
        TODO: route to your human review queue (Jira, Slack, email).
        The reviewer sees: task context, diff, judge verdict, confidence score.
        """
        logger.warning("[%s] → Human review queue. Confidence: %d", session_id, verdict.confidence)

    def _build_result(self, session_id: str, outcome: str, start_ms: int, **kwargs) -> dict:
        return {
            "session_id": session_id,
            "outcome": outcome,
            "duration_ms": int(time.monotonic() * 1000) - start_ms,
            **kwargs,
        }
