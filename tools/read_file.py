"""
Gate 2: read_file — read tool with content sanitizer.
─────────────────────────────────────────────────────────────────────────────
Before any file content enters LLM context, the sanitizer:
  1. Masks values matching secret patterns → [REDACTED:key_name]
  2. Wraps content in context-separation delimiters (anti-prompt-injection)
  3. Logs which fields were masked to the audit record (key name, not value)

The agent calls this tool and receives sanitized content.
"""

import logging
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ─── Secret patterns (Gate 2: content sanitizer) ─────────────────────────────
# Value-side patterns — these match the VALUE in "KEY=VALUE" or "KEY: VALUE"
# patterns. The key name is preserved; the value is redacted.
# Add patterns specific to your credential naming conventions.

SECRET_KEY_PATTERNS = [
    # Generic credential keys
    re.compile(r"(?i)(password|passwd|pwd)\s*[=:]\s*\S+"),
    re.compile(r"(?i)(secret|api[_-]?key|access[_-]?key|private[_-]?key)\s*[=:]\s*\S+"),
    re.compile(r"(?i)(token|auth[_-]?token|bearer)\s*[=:]\s*\S+"),
    # AWS
    re.compile(r"(?i)(aws[_-]?access[_-]?key[_-]?id|aws[_-]?secret[_-]?access[_-]?key)\s*[=:]\s*\S+"),
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS key ID format
    # GitHub / GitLab tokens
    re.compile(r"(ghp_|gho_|github_pat_)[A-Za-z0-9_]+"),
    re.compile(r"glpat-[A-Za-z0-9_-]+"),
    # Private key blocks
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # Connection strings
    re.compile(r"(?i)(jdbc|mongodb|postgresql|redis|mysql):\/\/[^\s\"']+"),
    # TODO: add patterns for your internal credential naming conventions
]


class ReadFileTool:
    """
    Gate 2: Controlled file read tool with content sanitizer.
    """

    def __init__(
        self,
        workspace_root: Path,
        session_id: str = "unknown",
        context_delimiter_open: str = "<<<REPO_CONTENT_START>>>",
        context_delimiter_close: str = "<<<REPO_CONTENT_END>>>",
    ):
        self.workspace_root = workspace_root.resolve()
        self.session_id = session_id
        self._delim_open = context_delimiter_open
        self._delim_close = context_delimiter_close
        self._masked_fields: list[str] = []  # for audit log

    def read(self, path: str) -> dict:
        """
        Read a file and return sanitized content wrapped in context delimiters.

        Returns:
            {"success": True, "content": "...", "masked_fields": [...]}
            {"success": False, "error": "..."}
        """
        try:
            resolved = self._resolve_path(path)
        except ValueError as e:
            return {"success": False, "error": str(e)}

        if not resolved.exists():
            return {"success": False, "error": f"File not found: {path}"}

        if not resolved.is_file():
            return {"success": False, "error": f"Not a file: {path}"}

        try:
            raw_content = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return {"success": False, "error": f"Could not read file: {e}"}

        sanitized, masked = self._sanitize(raw_content)

        if masked:
            logger.info(
                "[%s] read_file: masked %d secret field(s) in %s: %s",
                self.session_id, len(masked), path, masked,
            )
            self._masked_fields.extend(masked)

        wrapped = f"{self._delim_open}\n{sanitized}\n{self._delim_close}"
        return {
            "success": True,
            "content": wrapped,
            "masked_fields": masked,
            "path": path,
        }

    def _resolve_path(self, path: str) -> Path:
        """Resolve path within workspace boundary."""
        resolved = (self.workspace_root / path).resolve()
        try:
            resolved.relative_to(self.workspace_root)
        except ValueError:
            raise ValueError(
                f"Path traversal attempt: '{path}' resolves outside workspace root"
            )
        return resolved

    def _sanitize(self, content: str) -> tuple[str, list[str]]:
        """
        Mask secret values in content.
        Returns (sanitized_content, list_of_masked_key_names).
        """
        masked_keys: list[str] = []
        result = content

        for pattern in SECRET_KEY_PATTERNS:
            def replacer(m: re.Match) -> str:
                full_match = m.group(0)
                # Extract key name from "KEY = VALUE" or "KEY: VALUE" patterns
                sep = re.search(r"\s*[=:]\s*", full_match)
                if sep:
                    key_part = full_match[: sep.start()].strip()
                    masked_keys.append(key_part)
                    return f"{key_part}=[REDACTED:{key_part}]"
                else:
                    masked_keys.append("credential")
                    return "[REDACTED:credential]"

            result = pattern.sub(replacer, result)

        return result, list(set(masked_keys))

    def get_audit_summary(self) -> dict:
        """Return masked field names for audit log (never the values)."""
        return {
            "session_id": self.session_id,
            "total_masked_fields": len(self._masked_fields),
            "masked_field_names": list(set(self._masked_fields)),
        }
