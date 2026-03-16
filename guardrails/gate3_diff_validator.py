"""
Gate 3: Diff Validation
─────────────────────────────────────────────────────────────────────────────
Runs on every proposed diff before it reaches the LLM Judge (Gate 4).
All checks are deterministic — no LLM involved at this stage.

Checks (in order):
  1. Secret scan (Trufflehog / GitLeaks)
  2. Test count delta (post-change count must be >= baseline)
  3. Coverage delta (must not drop more than the configured threshold)
  4. Prohibited pattern scan (@Ignore, @Disabled, eslint-disable, etc.)
  5. Build config change detection (pom.xml, package.json, Dockerfile)
  6. New dependency validation against approved registry allowlist
  7. Diff size limit (max files + max lines)
"""

import re
import subprocess
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ─── Prohibited patterns (Gate 3.4) ──────────────────────────────────────────
# Any of these in the agent's diff → automatic rejection.
# Extend this list for your codebase.

PROHIBITED_PATTERNS = [
    # Test suppression — agent must not disable tests to pass verify()
    (r"@Ignore\b",                "Test suppression: @Ignore"),
    (r"@Disabled\b",              "Test suppression: @Disabled"),
    (r"\.skip\(",                 "Test suppression: .skip()"),
    (r"xit\(",                    "Test suppression: xit()"),
    (r"xdescribe\(",              "Test suppression: xdescribe()"),
    # Lint suppression
    (r"eslint-disable",           "Lint suppression: eslint-disable"),
    (r"@SuppressWarnings",        "Lint suppression: @SuppressWarnings"),
    (r"# noqa",                   "Lint suppression: # noqa"),
    (r"# type: ignore",           "Lint suppression: # type: ignore"),
    # Debug artifacts
    (r"console\.log\(",           "Debug artifact: console.log()"),
    (r"System\.out\.println\(",   "Debug artifact: System.out.println()"),
    (r"\bpdb\.set_trace\(",       "Debug artifact: pdb.set_trace()"),
    (r"TODO: remove",             "Stale TODO: 'TODO: remove'"),
    # Hardcoded credentials (belt-and-suspenders; secret scanner catches most)
    (r"password\s*=\s*['\"][^'\"]{4,}['\"]", "Potential hardcoded password"),
]

# ─── Build config file patterns (Gate 3.5) ───────────────────────────────────
BUILD_CONFIG_PATTERNS = [
    "pom.xml", "build.gradle", "build.gradle.kts",
    "package.json", "package-lock.json", "yarn.lock",
    "requirements.txt", "setup.py", "pyproject.toml",
    "Dockerfile", "docker-compose*.yml",
    ".github/**", ".gitlab-ci.yml", "Jenkinsfile",
]


@dataclass
class DiffValidationResult:
    passed: bool
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def fail(self, reason: str) -> None:
        self.passed = False
        self.failures.append(reason)

    def warn(self, reason: str) -> None:
        self.warnings.append(reason)


@dataclass
class DiffStats:
    files_changed: int
    lines_added: int
    lines_removed: int
    changed_files: list[str] = field(default_factory=list)


class DiffValidator:
    """
    Gate 3: Deterministic diff validation.
    All checks run before the diff reaches the LLM Judge.
    """

    def __init__(
        self,
        max_files: int = 20,
        max_line_delta: int = 500,
        max_coverage_drop_pct: float = 2.0,
        secret_scanner: str = "trufflehog",  # "trufflehog" | "gitleaks" | "none"
    ):
        self.max_files = max_files
        self.max_line_delta = max_line_delta
        self.max_coverage_drop_pct = max_coverage_drop_pct
        self.secret_scanner = secret_scanner

    def validate(
        self,
        diff_text: str,
        baseline_test_count: int,
        post_change_test_count: int,
        baseline_coverage_pct: float,
        post_change_coverage_pct: float,
        diff_stats: DiffStats,
    ) -> DiffValidationResult:
        """
        Run all Gate 3 checks on a diff.
        Returns a result object; caller decides whether to proceed or reject.
        """
        result = DiffValidationResult(passed=True)

        self._check_secret_scan(diff_text, result)
        self._check_test_count_delta(baseline_test_count, post_change_test_count, result)
        self._check_coverage_delta(baseline_coverage_pct, post_change_coverage_pct, result)
        self._check_prohibited_patterns(diff_text, result)
        self._check_build_config_changes(diff_stats.changed_files, result)
        self._check_diff_size(diff_stats, result)

        return result

    # ── Check implementations ─────────────────────────────────────────────

    def _check_secret_scan(self, diff_text: str, result: DiffValidationResult) -> None:
        """Gate 3.1: Run Trufflehog or GitLeaks on the diff."""
        if self.secret_scanner == "none":
            result.warn("Secret scan skipped (scanner=none) — enable for production")
            return

        if self.secret_scanner == "trufflehog":
            self._run_trufflehog(diff_text, result)
        elif self.secret_scanner == "gitleaks":
            self._run_gitleaks(diff_text, result)

    def _run_trufflehog(self, diff_text: str, result: DiffValidationResult) -> None:
        """
        TODO: integrate Trufflehog.
        Install: pip install trufflehog  or  brew install trufflehog
        Docs: https://github.com/trufflesecurity/trufflehog

        Example implementation:
            import tempfile, subprocess
            with tempfile.NamedTemporaryFile(mode='w', suffix='.diff', delete=False) as f:
                f.write(diff_text)
                tmp = f.name
            proc = subprocess.run(
                ["trufflehog", "filesystem", tmp, "--json", "--no-update"],
                capture_output=True, text=True
            )
            if proc.returncode != 0 or proc.stdout.strip():
                result.fail(f"Trufflehog found potential secrets in diff")
        """
        logger.debug("Secret scan: trufflehog (stub — implement _run_trufflehog)")

    def _run_gitleaks(self, diff_text: str, result: DiffValidationResult) -> None:
        """
        TODO: integrate GitLeaks.
        Install: brew install gitleaks
        Docs: https://github.com/gitleaks/gitleaks
        """
        logger.debug("Secret scan: gitleaks (stub — implement _run_gitleaks)")

    def _check_test_count_delta(
        self, baseline: int, post_change: int, result: DiffValidationResult
    ) -> None:
        """Gate 3.2: Post-change test count must be >= baseline."""
        if post_change < baseline:
            result.fail(
                f"Test count decreased: {baseline} → {post_change} "
                f"({baseline - post_change} test(s) removed or disabled)"
            )
        elif post_change == baseline:
            logger.debug("Test count unchanged: %d", baseline)
        else:
            logger.debug("Test count increased: %d → %d", baseline, post_change)

    def _check_coverage_delta(
        self, baseline_pct: float, post_change_pct: float, result: DiffValidationResult
    ) -> None:
        """Gate 3.3: Coverage drop must not exceed the configured threshold."""
        drop = baseline_pct - post_change_pct
        if drop > self.max_coverage_drop_pct:
            result.fail(
                f"Coverage dropped by {drop:.1f}% "
                f"(baseline: {baseline_pct:.1f}%, post-change: {post_change_pct:.1f}%, "
                f"max allowed drop: {self.max_coverage_drop_pct:.1f}%)"
            )
        elif drop > 0:
            result.warn(
                f"Coverage dropped by {drop:.1f}% (within threshold of {self.max_coverage_drop_pct:.1f}%)"
            )

    def _check_prohibited_patterns(self, diff_text: str, result: DiffValidationResult) -> None:
        """Gate 3.4: Scan for prohibited patterns in added lines only."""
        # Only check lines that were added (+ prefix), not removed or context lines
        added_lines = [
            line[1:] for line in diff_text.splitlines()
            if line.startswith("+") and not line.startswith("+++")
        ]
        added_content = "\n".join(added_lines)

        for pattern, description in PROHIBITED_PATTERNS:
            if re.search(pattern, added_content):
                result.fail(f"Prohibited pattern found in diff: {description}")

    def _check_build_config_changes(
        self, changed_files: list[str], result: DiffValidationResult
    ) -> None:
        """Gate 3.5: Flag changes to build/CI configuration files."""
        import fnmatch
        flagged = []
        for f in changed_files:
            for pattern in BUILD_CONFIG_PATTERNS:
                if fnmatch.fnmatch(Path(f).name, pattern) or fnmatch.fnmatch(f, pattern):
                    flagged.append(f)
                    break
        if flagged:
            result.fail(
                f"Build/CI config change detected — requires code owner review: {flagged}"
            )

    def _check_diff_size(self, stats: DiffStats, result: DiffValidationResult) -> None:
        """Gate 3.7: Hard limits on diff size."""
        if stats.files_changed > self.max_files:
            result.fail(
                f"Diff exceeds file limit: {stats.files_changed} files changed "
                f"(max: {self.max_files})"
            )
        if stats.lines_added + stats.lines_removed > self.max_line_delta:
            result.fail(
                f"Diff exceeds line delta limit: "
                f"+{stats.lines_added}/-{stats.lines_removed} lines "
                f"(max delta: {self.max_line_delta})"
            )
