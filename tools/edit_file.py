"""
Gate 2: edit_file — write tool with deny list and change budget enforcement.
─────────────────────────────────────────────────────────────────────────────
This is NOT a pass-through to the filesystem. Every write goes through:
  1. Workspace boundary check (no path traversal)
  2. Deny list check (protected paths are hard-blocked)
  3. Change budget check (max files per session)

The agent calls this tool. It never calls the filesystem directly.
"""

import fnmatch
import logging
import os
from pathlib import Path
from typing import Optional

import yaml

logger = logging.getLogger(__name__)

# Load deny list from config at import time
_DENY_LIST: list[str] = []
_CONFIG_PATH = Path(__file__).parent.parent / "config" / "deny_list.yaml"

try:
    with open(_CONFIG_PATH) as f:
        _data = yaml.safe_load(f)
        _DENY_LIST = _data.get("deny_list", [])
except FileNotFoundError:
    logger.warning("deny_list.yaml not found at %s — no paths protected", _CONFIG_PATH)


class EditFileTool:
    """
    Gate 2: Controlled file write tool.

    Instantiate once per session. Tracks the change budget across all
    edit_file calls in that session.
    """

    def __init__(
        self,
        workspace_root: Path,
        max_files: int = 5,
        session_id: str = "unknown",
    ):
        self.workspace_root = workspace_root.resolve()
        self.max_files = max_files
        self.session_id = session_id
        self._edited_files: set[str] = set()

    @property
    def files_used(self) -> int:
        return len(self._edited_files)

    @property
    def budget_remaining(self) -> int:
        return self.max_files - self.files_used

    def write(self, path: str, content: str) -> dict:
        """
        Write content to a file.

        Returns:
            {"success": True} on success
            {"success": False, "error": "reason"} on rejection
        """
        try:
            resolved = self._resolve_and_validate(path)
        except EditFileRejected as e:
            logger.warning("[%s] edit_file REJECTED: %s → %s", self.session_id, path, e)
            return {"success": False, "error": str(e)}

        # Write the file
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(content, encoding="utf-8")
        self._edited_files.add(str(resolved.relative_to(self.workspace_root)))

        logger.info(
            "[%s] edit_file: wrote %s (%d files used / %d budget)",
            self.session_id, path, self.files_used, self.max_files,
        )
        return {"success": True, "files_used": self.files_used, "budget_remaining": self.budget_remaining}

    def _resolve_and_validate(self, path: str) -> Path:
        """Validate the path against all Gate 2 constraints."""
        # 1. Resolve against workspace root (catches ../ traversal)
        try:
            resolved = (self.workspace_root / path).resolve()
        except Exception as e:
            raise EditFileRejected(f"Path resolution failed: {e}")

        # 2. Workspace boundary check
        try:
            resolved.relative_to(self.workspace_root)
        except ValueError:
            raise EditFileRejected(
                f"Path traversal attempt: '{path}' resolves outside workspace root"
            )

        # 3. Symlink check (resolved path must still be inside workspace)
        if resolved.is_symlink():
            link_target = resolved.resolve()
            try:
                link_target.relative_to(self.workspace_root)
            except ValueError:
                raise EditFileRejected(
                    f"Symlink escape attempt: '{path}' → '{link_target}' (outside workspace)"
                )

        # 4. Deny list check
        relative = str(resolved.relative_to(self.workspace_root))
        denied_by = self._matches_deny_list(relative)
        if denied_by:
            raise EditFileRejected(
                f"Path '{path}' is protected by deny list rule '{denied_by}'"
            )

        # 5. Change budget check
        if relative not in self._edited_files and self.files_used >= self.max_files:
            raise EditFileRejected(
                f"Change budget exhausted: {self.files_used}/{self.max_files} files used. "
                f"Cannot edit '{path}'."
            )

        return resolved

    def _matches_deny_list(self, relative_path: str) -> Optional[str]:
        """Return the matching deny list pattern, or None if not denied."""
        for pattern in _DENY_LIST:
            if fnmatch.fnmatch(relative_path, pattern):
                return pattern
            if fnmatch.fnmatch(Path(relative_path).name, pattern):
                return pattern
        return None

    def get_session_summary(self) -> dict:
        return {
            "session_id": self.session_id,
            "files_edited": sorted(self._edited_files),
            "files_used": self.files_used,
            "max_files": self.max_files,
        }


class EditFileRejected(Exception):
    """Raised when an edit_file call is rejected by a Gate 2 constraint."""
    pass
