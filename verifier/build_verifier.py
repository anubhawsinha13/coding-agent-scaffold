"""
Layer 1: Verification Foundation — Build + Test + Lint
─────────────────────────────────────────────────────────────────────────────
The verify() tool: the agent's only feedback signal.
Build this FIRST, test it standalone against 3+ repos, before any agent code.

Architecture:
  verify(repo_path, branch) → VerifyResult
  ├── build_verifier.py     (this file) — compile step
  ├── test_verifier.py      — test count + coverage
  └── lint_verifier.py      — new violations only

The agent calls verify() as a single MCP tool call.
It receives a structured pass/fail with the specific failure reason.
"""

import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class BuildResult:
    success: bool
    ecosystem: str         # "maven" | "npm" | "python" | "unknown"
    duration_ms: int
    errors: list[str] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""


class BuildVerifier:
    """
    Detects the project ecosystem and runs the appropriate build command.
    Returns structured pass/fail — the agent never sees raw stdout.

    TODO: extend _detect_ecosystem() if you support additional build systems.
    """

    BUILD_TIMEOUT = 120  # seconds

    def verify(self, repo_path: Path) -> BuildResult:
        """
        Run a clean build for the repository at repo_path.
        Detects ecosystem automatically from project files.
        """
        import time
        start = time.monotonic()
        ecosystem = self._detect_ecosystem(repo_path)
        logger.info("Build verifier: detected ecosystem '%s' in %s", ecosystem, repo_path)

        try:
            if ecosystem == "maven":
                result = self._run_maven(repo_path)
            elif ecosystem == "npm":
                result = self._run_npm(repo_path)
            elif ecosystem == "python":
                result = self._run_python(repo_path)
            else:
                result = BuildResult(
                    success=False,
                    ecosystem=ecosystem,
                    duration_ms=0,
                    errors=[f"Unknown ecosystem — cannot run build verifier for '{repo_path.name}'"],
                )
        except subprocess.TimeoutExpired:
            result = BuildResult(
                success=False,
                ecosystem=ecosystem,
                duration_ms=self.BUILD_TIMEOUT * 1000,
                errors=["Build timed out after 120 seconds"],
            )

        result.duration_ms = int((time.monotonic() - start) * 1000)
        logger.info(
            "Build verifier: %s (%s) in %dms",
            "PASS" if result.success else "FAIL",
            ecosystem,
            result.duration_ms,
        )
        return result

    # ── Ecosystem detection ───────────────────────────────────────────────

    def _detect_ecosystem(self, repo_path: Path) -> str:
        if (repo_path / "pom.xml").exists():
            return "maven"
        if (repo_path / "build.gradle").exists() or (repo_path / "build.gradle.kts").exists():
            return "gradle"
        if (repo_path / "package.json").exists():
            return "npm"
        if (repo_path / "pyproject.toml").exists() or (repo_path / "requirements.txt").exists():
            return "python"
        return "unknown"

    # ── Build runners ─────────────────────────────────────────────────────

    def _run_maven(self, repo_path: Path) -> BuildResult:
        """
        TODO: verify mvn is installed in your container (see Dockerfile).
        """
        if not shutil.which("mvn"):
            return BuildResult(
                success=False, ecosystem="maven", duration_ms=0,
                errors=["mvn not found — install Maven in your container"],
            )
        proc = subprocess.run(
            ["mvn", "clean", "compile", "-q", "--no-transfer-progress"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=self.BUILD_TIMEOUT,
        )
        errors = self._extract_maven_errors(proc.stderr + proc.stdout)
        return BuildResult(
            success=proc.returncode == 0,
            ecosystem="maven",
            duration_ms=0,
            errors=errors,
            stdout=proc.stdout[-2000:],
            stderr=proc.stderr[-2000:],
        )

    def _run_npm(self, repo_path: Path) -> BuildResult:
        """
        TODO: verify node/npm is installed in your container.
        Uses npm ci (not npm install) for reproducibility.
        """
        if not shutil.which("npm"):
            return BuildResult(
                success=False, ecosystem="npm", duration_ms=0,
                errors=["npm not found — install Node.js in your container"],
            )
        # Install with --ignore-scripts (Gate 1: no postinstall code execution)
        install = subprocess.run(
            ["npm", "ci", "--ignore-scripts"],
            cwd=repo_path, capture_output=True, text=True, timeout=self.BUILD_TIMEOUT,
        )
        if install.returncode != 0:
            return BuildResult(
                success=False, ecosystem="npm", duration_ms=0,
                errors=["npm ci failed — see stderr for details"],
                stderr=install.stderr[-2000:],
            )
        # Build
        build = subprocess.run(
            ["npm", "run", "build"],
            cwd=repo_path, capture_output=True, text=True, timeout=self.BUILD_TIMEOUT,
        )
        return BuildResult(
            success=build.returncode == 0,
            ecosystem="npm",
            duration_ms=0,
            errors=[] if build.returncode == 0 else ["npm run build failed"],
            stdout=build.stdout[-2000:],
            stderr=build.stderr[-2000:],
        )

    def _run_python(self, repo_path: Path) -> BuildResult:
        """
        TODO: implement Python build verification for your project structure.
        For most Python projects, "build verification" = import check or type check.
        """
        proc = subprocess.run(
            ["python", "-m", "py_compile"],
            cwd=repo_path, capture_output=True, text=True, timeout=self.BUILD_TIMEOUT,
        )
        return BuildResult(
            success=proc.returncode == 0,
            ecosystem="python",
            duration_ms=0,
            errors=[] if proc.returncode == 0 else [proc.stderr],
        )

    def _extract_maven_errors(self, output: str) -> list[str]:
        """Extract ERROR and compilation failure lines from Maven output."""
        errors = []
        for line in output.splitlines():
            if "[ERROR]" in line or "BUILD FAILURE" in line:
                errors.append(line.strip())
        return errors[:20]  # cap to avoid flooding the agent context
