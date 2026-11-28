#!/usr/bin/env python3
"""ChatBridge Core Engine (Python 3.9+ standard library only).

Implements the ChatBridge 0.1 protocol:
  Paste -> Parse -> Preview -> Human Approve / Reject -> Execute -> [CHATBRIDGE_RESULT]

Core principles:
  - AI proposes. Human approves. ChatBridge executes. ChatBridge returns evidence.
  - Zero third-party runtime dependencies; zero LLM API calls.
  - Strict workspace containment, sensitive-file guard, SHA-256 preview hash lock,
    automatic file backups before modification/creation, rollback, and dynamic
    AI Setup / Developer Handoff generation from .chatbridge/ memory.
"""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_PROTOCOL: Dict[str, Any] = {
    "protocol_version": "0.1",
    "envelope": {
        "required": ["protocol_version", "id", "steps"],
        "optional": {"stop_on_error": True, "summary": ""},
    },
    "limits": {
        "read_file_max_bytes": 204800,
        "run_default_timeout_seconds": 60,
        "run_max_timeout_seconds": 600,
        "stdout_max_chars": 24000,
        "stderr_max_chars": 24000,
    },
    "sensitive_patterns": [
        ".env",
        ".env.*",
        "*.pem",
        "*.key",
        "*.p12",
        "*.pfx",
        "id_rsa*",
        "id_ed25519*",
        "*credentials*",
        "*secret*",
        "env_config.yaml",
    ],
    "actions": {
        "read_file": {
            "description": "Read a UTF-8 text file inside the workspace (up to 200 KB by default).",
            "required": ["path"],
            "optional": {"max_bytes": 204800},
        },
        "write_file": {
            "description": "Create or update a UTF-8 text file inside the workspace.",
            "required": ["path", "content"],
            "optional": {},
        },
        "run": {
            "description": "Execute an approved shell command inside the workspace.",
            "required": ["command"],
            "optional": {"timeout_seconds": 60},
        },
    },
}

DEFAULT_IGNORED_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "node_modules",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".idea",
    ".vscode",
}


class ChatBridgeError(Exception):
    """Raised when an action payload fails parsing, schema, or safety validation."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_hash(payload: Dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def extract_json_text(raw_text: str) -> str:
    """Extract JSON payload from raw text, optional [CHATBRIDGE_ACTION] tags, or a single code fence."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ChatBridgeError("Action input is empty.")

    stripped = raw_text.strip()

    tag_match = re.search(
        r"\[CHATBRIDGE_ACTION\]\s*(.*?)\s*\[/CHATBRIDGE_ACTION\]",
        stripped,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if tag_match:
        stripped = tag_match.group(1).strip()

    try:
        json.loads(stripped)
        return stripped
    except json.JSONDecodeError:
        pass

    fences = re.findall(r"```(?:json)?\s*\r?\n(.*?)\r?\n```", stripped, flags=re.DOTALL | re.IGNORECASE)
    json_candidates: List[str] = []
    for block in fences:
        candidate = block.strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and "steps" in parsed:
                json_candidates.append(candidate)
        except json.JSONDecodeError:
            continue

    if len(json_candidates) == 1:
        return json_candidates[0]
    if len(json_candidates) > 1:
        raise ChatBridgeError(
            "Multiple JSON action blocks found in pasted text. Paste exactly one ChatBridge Action."
        )

    raise ChatBridgeError("Invalid JSON payload. Paste valid JSON or a single ```json code block.")


def format_result_block(results: List[Dict[str, Any]], meta: Optional[Dict[str, Any]] = None) -> str:
    """Format execution results inside the canonical [CHATBRIDGE_RESULT] block."""
    if meta:
        body_obj: Any = {"action_id": meta.get("id"), "status": meta.get("status"), "steps": results}
    else:
        body_obj = results
    serialized = json.dumps(body_obj, ensure_ascii=False, indent=2)
    return f"[CHATBRIDGE_RESULT]\n{serialized}\n[/CHATBRIDGE_RESULT]"


class ChatBridge:
    """Stateful workspace bridge managing protocol validation, preview, execution, backup, and memory."""

    def __init__(self, workspace_root: Path, engine_root: Optional[Path] = None) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.engine_root = Path(engine_root).resolve() if engine_root else Path(__file__).resolve().parent
        self.meta_dir = self.workspace_root / ".chatbridge"
        self.history_dir = self.meta_dir / "history"
        self.backups_dir = self.meta_dir / "backups"
        self._pending_previews: Dict[str, Dict[str, Any]] = {}

    def load_protocol(self) -> Dict[str, Any]:
        for base in (self.workspace_root, self.engine_root):
            proto_path = base / ".chatbridge" / "protocol.json"
            if proto_path.is_file():
                try:
                    return json.loads(proto_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    break
        return json.loads(json.dumps(DEFAULT_PROTOCOL))

    def load_state(self) -> Dict[str, Any]:
        for base in (self.workspace_root, self.engine_root):
            state_path = base / ".chatbridge" / "STATE.json"
            if state_path.is_file():
                try:
                    return json.loads(state_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    break
        return {
            "version": "0.1.0",
            "protocol_version": self.load_protocol().get("protocol_version", "0.1"),
            "python_min": "3.9",
            "node_required": False,
            "git_required": False,
            "validated_scenarios": [],
        }

    def resolve_workspace_path(self, rel_path: str) -> Tuple[Path, str]:
        """Resolve a user/AI-supplied relative path strictly inside workspace_root."""
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ChatBridgeError("Path must be a non-empty relative string.")

        raw = rel_path.strip()
        if "\x00" in raw:
            raise ChatBridgeError("Path contains null byte.")

        p = Path(raw)
        if p.is_absolute() or (os.name == "nt" and p.drive):
            raise ChatBridgeError(f"Absolute paths are forbidden: {rel_path!r}")

        candidate = (self.workspace_root / p).resolve()
        try:
            norm_rel = candidate.relative_to(self.workspace_root).as_posix()
        except ValueError as exc:
            raise ChatBridgeError(f"Path escapes workspace boundary: {rel_path!r}") from exc

        if norm_rel in ("", "."):
            raise ChatBridgeError("Path must point to a file inside workspace, not the workspace root.")

        self._check_sensitive_path(norm_rel)
        return candidate, norm_rel

    def _check_sensitive_path(self, norm_rel: str) -> None:
        protocol = self.load_protocol()
        patterns = protocol.get("sensitive_patterns", DEFAULT_PROTOCOL["sensitive_patterns"])
        parts = norm_rel.split("/")
        basename = parts[-1].lower()
        norm_lower = norm_rel.lower()

        if parts[0] == ".chatbridge" and len(parts) >= 2 and parts[1] in {"backups", "pending_previews.json"}:
            raise ChatBridgeError(f"Internal ChatBridge storage is protected: {norm_rel}")

        for pattern in patterns:
            pat = pattern.lower()
            if fnmatch.fnmatch(basename, pat) or fnmatch.fnmatch(norm_lower, pat):
                raise ChatBridgeError(
                    f"Sensitive file policy blocked access to '{norm_rel}' (matched pattern '{pattern}')."
                )

    def parse_and_validate(self, raw_text: str) -> Dict[str, Any]:
        """Parse raw JSON text and validate against protocol.json without touching workspace files."""
        cleaned = extract_json_text(raw_text)
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ChatBridgeError(f"JSON decode error at line {exc.lineno}, col {exc.colno}: {exc.msg}") from exc

        if not isinstance(data, dict):
            raise ChatBridgeError("Top-level Action must be a JSON object.")

        protocol = self.load_protocol()
        expected_ver = str(protocol.get("protocol_version", "0.1"))
        actual_ver = str(data.get("protocol_version", ""))
        if actual_ver != expected_ver:
            raise ChatBridgeError(
                f"Unsupported protocol_version {actual_ver!r}; expected {expected_ver!r}."
            )

        action_id = data.get("id")
        if not isinstance(action_id, str) or not action_id.strip():
            raise ChatBridgeError("Action 'id' must be a non-empty string.")
        if not re.match(r"^[A-Za-z0-9_.:-]+$", action_id.strip()):
            raise ChatBridgeError(
                "Action 'id' may only contain ASCII letters, digits, hyphens, underscores, dots, or colons."
            )

        stop_on_error = data.get("stop_on_error", True)
        if not isinstance(stop_on_error, bool):
            raise ChatBridgeError("'stop_on_error' must be a boolean.")

        steps = data.get("steps")
        if not isinstance(steps, list) or len(steps) == 0:
            raise ChatBridgeError("Action 'steps' must be a non-empty list.")
        if len(steps) > 25:
            raise ChatBridgeError("Action 'steps' exceeds safety limit of 25 steps per batch.")

        limits = protocol.get("limits", DEFAULT_PROTOCOL["limits"])
        allowed_actions = protocol.get("actions", DEFAULT_PROTOCOL["actions"])
        normalized_steps: List[Dict[str, Any]] = []

        for idx, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                raise ChatBridgeError(f"Step {idx} must be a JSON object.")
            step_type = step.get("type")
            if not isinstance(step_type, str) or step_type not in allowed_actions:
                supported = ", ".join(sorted(allowed_actions.keys()))
                raise ChatBridgeError(f"Step {idx} has unknown type {step_type!r}. Supported: {supported}.")

            spec = allowed_actions[step_type]
            for req_key in spec.get("required", []):
                if req_key not in step:
                    raise ChatBridgeError(f"Step {idx} ({step_type}) missing required field {req_key!r}.")

            allowed_keys = {"type"} | set(spec.get("required", [])) | set(spec.get("optional", {}).keys())
            unknown_keys = set(step.keys()) - allowed_keys
            if unknown_keys:
                raise ChatBridgeError(
                    f"Step {idx} ({step_type}) has unsupported fields: {', '.join(sorted(unknown_keys))}."
                )

            if step_type == "read_file":
                _, norm_rel = self.resolve_workspace_path(step["path"])
                max_bytes = step.get("max_bytes", limits.get("read_file_max_bytes", 204800))
                if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
                    raise ChatBridgeError(f"Step {idx} (read_file) 'max_bytes' must be a positive integer.")
                hard_cap = int(limits.get("read_file_max_bytes", 204800))
                if max_bytes > hard_cap:
                    raise ChatBridgeError(
                        f"Step {idx} (read_file) 'max_bytes' ({max_bytes}) exceeds protocol cap ({hard_cap})."
                    )
                normalized_steps.append({"type": "read_file", "path": norm_rel, "max_bytes": max_bytes})

            elif step_type == "write_file":
                _, norm_rel = self.resolve_workspace_path(step["path"])
                content = step["content"]
                if not isinstance(content, str):
                    raise ChatBridgeError(f"Step {idx} (write_file) 'content' must be a string.")
                normalized_steps.append({"type": "write_file", "path": norm_rel, "content": content})

            elif step_type == "run":
                command = step["command"]
                if not isinstance(command, str) or not command.strip():
                    raise ChatBridgeError(f"Step {idx} (run) 'command' must be a non-empty string.")
                default_timeout = int(limits.get("run_default_timeout_seconds", 60))
                max_timeout = int(limits.get("run_max_timeout_seconds", 600))
                timeout = step.get("timeout_seconds", default_timeout)
                if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
                    raise ChatBridgeError(f"Step {idx} (run) 'timeout_seconds' must be a positive number.")
                if timeout > max_timeout:
                    raise ChatBridgeError(
                        f"Step {idx} (run) 'timeout_seconds' ({timeout}) exceeds max ({max_timeout}s)."
                    )
                normalized_steps.append(
                    {"type": "run", "command": command.strip(), "timeout_seconds": int(timeout)}
                )

        normalized: Dict[str, Any] = {
            "protocol_version": expected_ver,
            "id": action_id.strip(),
            "stop_on_error": stop_on_error,
            "steps": normalized_steps,
        }
        if isinstance(data.get("summary"), str) and data["summary"].strip():
            normalized["summary"] = data["summary"].strip()
        return normalized

    def preview(self, raw_text: str) -> Dict[str, Any]:
        """Generate a side-effect-free preview with unified diffs, warnings, and a SHA-256 lock token."""
        normalized = self.parse_and_validate(raw_text)
        preview_hash = canonical_hash(normalized)
        step_previews: List[Dict[str, Any]] = []

        for idx, step in enumerate(normalized["steps"], start=1):
            stype = step["type"]
            if stype == "read_file":
                target, norm_rel = self.resolve_workspace_path(step["path"])
                exists = target.is_file()
                size_bytes = target.stat().st_size if exists else None
                will_exceed = bool(exists and size_bytes is not None and size_bytes > step["max_bytes"])
                step_previews.append(
                    {
                        "step": idx,
                        "type": "read_file",
                        "path": norm_rel,
                        "exists": exists,
                        "size_bytes": size_bytes,
                        "max_bytes": step["max_bytes"],
                        "warning": (
                            f"File size ({size_bytes} B) exceeds max_bytes ({step['max_bytes']} B)."
                            if will_exceed
                            else (None if exists else "File does not exist yet (step will return error).")
                        ),
                    }
                )

            elif stype == "write_file":
                target, norm_rel = self.resolve_workspace_path(step["path"])
                exists = target.is_file()
                old_text = ""
                binary_warning: Optional[str] = None
                if exists:
                    try:
                        old_text = target.read_text(encoding="utf-8")
                    except UnicodeDecodeError:
                        binary_warning = "Existing file is not valid UTF-8; diff omitted."

                new_text = step["content"]
                operation = "MODIFY" if exists else "CREATE"
                if binary_warning:
                    diff_text = f"--- a/{norm_rel}\n+++ b/{norm_rel}\n@@ binary file overwrite @@"
                else:
                    diff_lines = list(
                        difflib.unified_diff(
                            old_text.splitlines(keepends=True),
                            new_text.splitlines(keepends=True),
                            fromfile=f"a/{norm_rel}" if exists else "/dev/null",
                            tofile=f"b/{norm_rel}",
                            n=3,
                        )
                    )
                    diff_text = "".join(diff_lines) if diff_lines else "(no content changes)"

                step_previews.append(
                    {
                        "step": idx,
                        "type": "write_file",
                        "operation": operation,
                        "path": norm_rel,
                        "new_bytes": len(new_text.encode("utf-8")),
                        "diff": diff_text,
                        "warning": binary_warning,
                    }
                )

            elif stype == "run":
                step_previews.append(
                    {
                        "step": idx,
                        "type": "run",
                        "command": step["command"],
                        "timeout_seconds": step["timeout_seconds"],
                        "cwd": str(self.workspace_root),
                        "warning": (
                            "Executes on your local machine with your current OS user permissions "
                            f"inside {self.workspace_root}."
                        ),
                    }
                )

        record = {
            "preview_hash": preview_hash,
            "created_at": utc_now_iso(),
            "action": normalized,
            "step_previews": step_previews,
        }
        self._pending_previews[preview_hash] = record
        return record

    def reject(self, preview_hash: str) -> Dict[str, Any]:
        """Discard a previewed action with zero workspace side effects."""
        removed = self._pending_previews.pop(preview_hash, None)
        if removed is None:
            raise ChatBridgeError("Unknown or expired preview_hash; nothing was executed.")

        rejected_steps = [
            {"step": idx, "type": s["type"], "status": "rejected_by_user"}
            for idx, s in enumerate(removed["action"]["steps"], start=1)
        ]
        return {
            "status": "rejected",
            "action_id": removed["action"]["id"],
            "preview_hash": preview_hash,
            "steps": rejected_steps,
            "result_text": format_result_block(
                rejected_steps, {"id": removed["action"]["id"], "status": "rejected"}
            ),
        }

    def approve_and_execute(self, preview_hash: str, raw_text: Optional[str] = None) -> Dict[str, Any]:
        """Verify preview_hash matches the exact reviewed payload, then execute locally."""
        pending = self._pending_previews.get(preview_hash)
        if pending is None:
            raise ChatBridgeError(
                "Action has not been previewed or preview_hash expired. Click Preview before Approve."
            )

        if raw_text is not None:
            re_normalized = self.parse_and_validate(raw_text)
            actual_hash = canonical_hash(re_normalized)
            if actual_hash != preview_hash:
                raise ChatBridgeError(
                    "Hash mismatch: Action text was modified after Preview. Please Preview again before approving."
                )

        self._pending_previews.pop(preview_hash, None)
        return self._execute_normalized(pending["action"], preview_hash=preview_hash)

    def _execute_normalized(self, action: Dict[str, Any], preview_hash: str) -> Dict[str, Any]:
        protocol = self.load_protocol()
        limits = protocol.get("limits", DEFAULT_PROTOCOL["limits"])
        stdout_cap = int(limits.get("stdout_max_chars", 24000))
        stderr_cap = int(limits.get("stderr_max_chars", 24000))

        batch_ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        batch_id = f"{batch_ts}_{action['id']}_{preview_hash[:8]}"
        backup_manifest: List[Dict[str, Any]] = []
        step_results: List[Dict[str, Any]] = []
        overall_status = "success"

        for idx, step in enumerate(action["steps"], start=1):
            stype = step["type"]
            try:
                if stype == "read_file":
                    res = self._exec_read_file(idx, step)
                elif stype == "write_file":
                    res = self._exec_write_file(idx, step, batch_id, backup_manifest)
                elif stype == "run":
                    res = self._exec_run(idx, step, stdout_cap, stderr_cap)
                else:
                    raise ChatBridgeError(f"Unsupported step type: {stype}")
            except Exception as exc:
                res = {
                    "step": idx,
                    "type": stype,
                    "status": "error",
                    "error": str(exc),
                }

            step_results.append(res)
            if res.get("status") != "success":
                overall_status = "error"
                if action.get("stop_on_error", True):
                    for rem_idx in range(idx + 1, len(action["steps"]) + 1):
                        rem_step = action["steps"][rem_idx - 1]
                        step_results.append(
                            {
                                "step": rem_idx,
                                "type": rem_step["type"],
                                "status": "skipped",
                                "reason": f"Stopped after error in step {idx}",
                            }
                        )
                    break

        self._persist_history_and_backups(batch_id, action, preview_hash, overall_status, step_results, backup_manifest)

        result_text = format_result_block(step_results)
        return {
            "batch_id": batch_id,
            "action_id": action["id"],
            "preview_hash": preview_hash,
            "status": overall_status,
            "steps": step_results,
            "has_backup": bool(backup_manifest),
            "result_text": result_text,
        }

    def _exec_read_file(self, step_num: int, step: Dict[str, Any]) -> Dict[str, Any]:
        target, norm_rel = self.resolve_workspace_path(step["path"])
        if not target.exists():
            return {
                "step": step_num,
                "type": "read_file",
                "path": norm_rel,
                "status": "error",
                "error": f"File not found: {norm_rel}",
            }
        if not target.is_file():
            return {
                "step": step_num,
                "type": "read_file",
                "path": norm_rel,
                "status": "error",
                "error": f"Path is not a regular file: {norm_rel}",
            }

        raw_bytes = target.read_bytes()
        max_bytes = step["max_bytes"]
        if len(raw_bytes) > max_bytes:
            return {
                "step": step_num,
                "type": "read_file",
                "path": norm_rel,
                "status": "error",
                "size_bytes": len(raw_bytes),
                "error": f"File size ({len(raw_bytes)} bytes) exceeds max_bytes ({max_bytes} bytes).",
            }

        try:
            content = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return {
                "step": step_num,
                "type": "read_file",
                "path": norm_rel,
                "status": "error",
                "error": f"File is not valid UTF-8 text: {norm_rel}. Use a Context Adapter for binary files.",
            }

        return {
            "step": step_num,
            "type": "read_file",
            "path": norm_rel,
            "status": "success",
            "size_bytes": len(raw_bytes),
            "content": content,
        }

    def _exec_write_file(
        self,
        step_num: int,
        step: Dict[str, Any],
        batch_id: str,
        backup_manifest: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        target, norm_rel = self.resolve_workspace_path(step["path"])
        existed = target.is_file()

        backup_dir = self.backups_dir / batch_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        already_recorded = any(item["path"] == norm_rel for item in backup_manifest)

        if not already_recorded:
            if existed:
                backup_file = backup_dir / "files" / norm_rel
                backup_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup_file)
                backup_manifest.append({"path": norm_rel, "existed": True, "backup_rel": f"files/{norm_rel}"})
            else:
                backup_manifest.append({"path": norm_rel, "existed": False, "backup_rel": None})

        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = step["content"].encode("utf-8")
        target.write_bytes(encoded)

        return {
            "step": step_num,
            "type": "write_file",
            "path": norm_rel,
            "operation": "MODIFY" if existed else "CREATE",
            "bytes_written": len(encoded),
            "status": "success",
        }

    def _exec_run(
        self,
        step_num: int,
        step: Dict[str, Any],
        stdout_cap: int,
        stderr_cap: int,
    ) -> Dict[str, Any]:
        env = os.environ.copy()
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")

        try:
            proc = subprocess.run(
                step["command"],
                shell=True,
                cwd=str(self.workspace_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=step["timeout_seconds"],
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            err = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
            return {
                "step": step_num,
                "type": "run",
                "command": step["command"],
                "status": "timeout",
                "timeout_seconds": step["timeout_seconds"],
                "stdout": self._truncate(out, stdout_cap),
                "stderr": self._truncate(err, stderr_cap),
            }

        status = "success" if proc.returncode == 0 else "error"
        return {
            "step": step_num,
            "type": "run",
            "command": step["command"],
            "status": status,
            "exit_code": proc.returncode,
            "stdout": self._truncate(proc.stdout or "", stdout_cap),
            "stderr": self._truncate(proc.stderr or "", stderr_cap),
        }

    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        omitted = len(text) - limit
        return f"{text[:limit]}\n...[truncated {omitted} chars]"

    def _persist_history_and_backups(
        self,
        batch_id: str,
        action: Dict[str, Any],
        preview_hash: str,
        overall_status: str,
        step_results: List[Dict[str, Any]],
        backup_manifest: List[Dict[str, Any]],
    ) -> None:
        self.history_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "batch_id": batch_id,
            "executed_at": utc_now_iso(),
            "action_id": action["id"],
            "preview_hash": preview_hash,
            "status": overall_status,
            "action": action,
            "steps": step_results,
            "backups": backup_manifest,
        }
        (self.history_dir / f"{batch_id}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if backup_manifest:
            backup_dir = self.backups_dir / batch_id
            backup_dir.mkdir(parents=True, exist_ok=True)
            (backup_dir / "manifest.json").write_text(
                json.dumps(
                    {"batch_id": batch_id, "created_at": record["executed_at"], "files": backup_manifest},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

    def list_history(self, limit: int = 15) -> List[Dict[str, Any]]:
        if not self.history_dir.is_dir():
            return []
        files = sorted(self.history_dir.glob("*.json"), key=lambda p: p.name, reverse=True)[:limit]
        items: List[Dict[str, Any]] = []
        for f in files:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                items.append(
                    {
                        "batch_id": data.get("batch_id", f.stem),
                        "executed_at": data.get("executed_at"),
                        "action_id": data.get("action_id"),
                        "status": data.get("status"),
                        "step_count": len(data.get("steps", [])),
                        "can_rollback": bool(data.get("backups")) and not data.get("rolled_back", False),
                        "rolled_back": bool(data.get("rolled_back", False)),
                    }
                )
            except (OSError, json.JSONDecodeError):
                continue
        return items

    def rollback_batch(self, batch_id: Optional[str] = None) -> Dict[str, Any]:
        """Restore files modified or created by the specified (or latest) write batch."""
        if not self.backups_dir.is_dir():
            raise ChatBridgeError("No backups available to roll back.")

        if batch_id is None:
            candidates = sorted(
                [d for d in self.backups_dir.iterdir() if d.is_dir() and (d / "manifest.json").is_file()],
                key=lambda p: p.name,
                reverse=True,
            )
            target_manifest = None
            for cand in candidates:
                hist_file = self.history_dir / f"{cand.name}.json"
                if hist_file.is_file():
                    hist_data = json.loads(hist_file.read_text(encoding="utf-8"))
                    if hist_data.get("rolled_back"):
                        continue
                target_manifest = cand / "manifest.json"
                batch_id = cand.name
                break
            if target_manifest is None or batch_id is None:
                raise ChatBridgeError("No un-rolled-back write batches found.")
        else:
            if "/" in batch_id or "\\" in batch_id or ".." in batch_id:
                raise ChatBridgeError("Invalid batch_id.")
            target_manifest = self.backups_dir / batch_id / "manifest.json"
            if not target_manifest.is_file():
                raise ChatBridgeError(f"Backup manifest not found for batch_id={batch_id!r}.")

        manifest = json.loads(target_manifest.read_text(encoding="utf-8"))
        restored: List[Dict[str, str]] = []

        for entry in reversed(manifest.get("files", [])):
            target, norm_rel = self.resolve_workspace_path(entry["path"])
            if entry.get("existed"):
                backup_src = self.backups_dir / batch_id / entry["backup_rel"]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_src, target)
                restored.append({"path": norm_rel, "action": "restored_previous_version"})
            else:
                if target.is_file():
                    target.unlink()
                    restored.append({"path": norm_rel, "action": "deleted_created_file"})

        hist_file = self.history_dir / f"{batch_id}.json"
        if hist_file.is_file():
            hist_data = json.loads(hist_file.read_text(encoding="utf-8"))
            hist_data["rolled_back"] = True
            hist_data["rolled_back_at"] = utc_now_iso()
            hist_file.write_text(json.dumps(hist_data, ensure_ascii=False, indent=2), encoding="utf-8")

        return {"batch_id": batch_id, "status": "rolled_back", "restored": restored}

    def workspace_tree(self, max_entries: int = 120, max_depth: int = 4) -> List[str]:
        """Return a concise, deterministic list of workspace relative paths."""
        entries: List[str] = []

        def _walk(current: Path, depth: int) -> None:
            if len(entries) >= max_entries or depth > max_depth:
                return
            try:
                children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return

            for child in children:
                if len(entries) >= max_entries:
                    return
                name = child.name
                if name in DEFAULT_IGNORED_DIRS:
                    continue
                if current == self.workspace_root and name == ".chatbridge":
                    entries.append(".chatbridge/")
                    for mem_file in ("PROJECT.md", "ROADMAP.md", "CHANGELOG.md", "protocol.json", "STATE.json"):
                        if (child / mem_file).is_file() and len(entries) < max_entries:
                            entries.append(f".chatbridge/{mem_file}")
                    continue

                rel = child.relative_to(self.workspace_root).as_posix()
                if child.is_dir():
                    entries.append(f"{rel}/")
                    _walk(child, depth + 1)
                else:
                    entries.append(rel)

        _walk(self.workspace_root, 1)
        return entries

    def runtime_summary(self) -> Dict[str, Any]:
        return {
            "python_version": platform.python_version(),
            "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "workspace_name": self.workspace_root.name,
        }

    def _read_memory_doc(self, filename: str, fallback: str = "") -> str:
        for base in (self.workspace_root, self.engine_root):
            candidate = base / ".chatbridge" / filename
            if candidate.is_file():
                try:
                    return candidate.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
        return fallback

    def generate_ai_setup(self) -> str:
        """Dynamically generate a concise Level-1 Bootstrap prompt for a fresh Chat-only AI session."""
        protocol = self.load_protocol()
        state = self.load_state()
        rt = self.runtime_summary()
        tree = self.workspace_tree(max_entries=80, max_depth=3)
        tree_block = "\n".join(f"- {item}" for item in tree) if tree else "- (empty workspace)"

        actions_desc = []
        for name, spec in protocol.get("actions", {}).items():
            req = ", ".join(spec.get("required", []))
            opt = ", ".join(f"{k}={v!r}" for k, v in spec.get("optional", {}).items())
            sig = f"required: [{req}]" + (f"; optional: [{opt}]" if opt else "")
            actions_desc.append(f"- `{name}` ({sig}): {spec.get('description', '')}")
        actions_text = "\n".join(actions_desc)

        return (
            "# ChatBridge AI Session Setup\n\n"
            "You are collaborating with me through **ChatBridge**, a local human-approved execution bridge.\n"
            "You are a **Chat-only AI**: you have NO direct access to my filesystem, shell, MCP, or network.\n\n"
            "## Environment & Protocol\n"
            f"- ChatBridge Version: `{state.get('version', '0.1.0')}` | Protocol: `{protocol.get('protocol_version', '0.1')}`\n"
            f"- Local Runtime: Python `{rt['python_version']}` on `{rt['platform']}`\n"
            f"- Active Workspace: `{rt['workspace_name']}/`\n\n"
            "## Available Actions\n"
            f"{actions_text}\n\n"
            "## Action JSON Schema\n"
            "When you want to inspect files, edit code, or run a command, output **one** JSON block:\n"
            "```json\n"
            "{\n"
            f'  "protocol_version": "{protocol.get("protocol_version", "0.1")}",\n'
            '  "id": "short-meaningful-step-id",\n'
            '  "stop_on_error": true,\n'
            '  "steps": [\n'
            '    {"type": "read_file", "path": "README.md"}\n'
            "  ]\n"
            "}\n"
            "```\n\n"
            "## Strict Interaction Rules\n"
            "1. **Never assume local file contents or installed packages.** Read only what you need via `read_file`, or probe via `run`.\n"
            "2. **Never assume an action succeeded** until I paste back a `[CHATBRIDGE_RESULT] ... [/CHATBRIDGE_RESULT]` block.\n"
            "3. **Work in small, verifiable steps.** State what this step verifies and wait for my `[CHATBRIDGE_RESULT]`.\n"
            "4. All paths must be relative to the workspace root.\n\n"
            "## Current Workspace Tree (Level 1 Snapshot)\n"
            f"{tree_block}\n"
        )

    def generate_developer_handoff(self, max_changelog_chars: int = 3000) -> str:
        """Dynamically assemble full Developer Handoff for continuing ChatBridge development in a blind session."""
        protocol = self.load_protocol()
        state = self.load_state()
        rt = self.runtime_summary()
        project_md = self._read_memory_doc("PROJECT.md", "(PROJECT.md not found)")
        roadmap_md = self._read_memory_doc("ROADMAP.md", "(ROADMAP.md not found)")
        changelog_md = self._read_memory_doc("CHANGELOG.md", "(CHANGELOG.md not found)")
        if len(changelog_md) > max_changelog_chars:
            changelog_md = changelog_md[:max_changelog_chars] + "\n...[older changelog entries omitted]"

        tree = self.workspace_tree(max_entries=120, max_depth=4)
        tree_block = "\n".join(f"- {item}" for item in tree) if tree else "- (empty workspace)"

        return (
            "# ChatBridge Developer Handoff (Blind Session Continuity)\n\n"
            "You are picking up development of **ChatBridge** in a brand-new Chat-only AI session.\n"
            "Use ChatBridge itself (dogfooding) to read files, propose changes, run `unittest`, and iterate.\n\n"
            "## Runtime & Machine-Verified State (`STATE.json`)\n"
            f"- Runtime: Python `{rt['python_version']}` on `{rt['platform']}`\n"
            "```json\n"
            f"{json.dumps(state, ensure_ascii=False, indent=2)}\n"
            "```\n\n"
            "## Protocol Source of Truth (`protocol.json`)\n"
            "```json\n"
            f"{json.dumps(protocol, ensure_ascii=False, indent=2)}\n"
            "```\n\n"
            "## Project Definition (`PROJECT.md`)\n"
            f"{project_md}\n\n"
            "## Roadmap (`ROADMAP.md`)\n"
            f"{roadmap_md}\n\n"
            "## Recent Changelog & Learned Lessons (`CHANGELOG.md`)\n"
            f"{changelog_md}\n\n"
            "## Current Workspace Tree\n"
            f"{tree_block}\n\n"
            "## Dogfooding Rules for This Session\n"
            "1. Do NOT repeat designs already marked as rejected/replaced in `CHANGELOG.md` (`Learned`).\n"
            "2. Before modifying any file, inspect its current content with `read_file`.\n"
            "3. Propose one focused ChatBridge JSON Action at a time, run `python -m unittest discover -s tests -v` via `run`, "
            "and wait for `[CHATBRIDGE_RESULT]`.\n"
            "4. Update `.chatbridge/CHANGELOG.md`, `.chatbridge/ROADMAP.md`, and `.chatbridge/STATE.json` when capabilities change.\n"
        )


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chatbridge",
        description="ChatBridge CLI (Python 3.9+ stdlib human-approved execution bridge).",
    )
    parser.add_argument(
        "--workspace",
        default=".",
        help="Target workspace root directory (default: current directory).",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_preview = sub.add_parser("preview", help="Validate and preview an Action JSON file without executing.")
    p_preview.add_argument("action_file", help="Path to JSON file containing a ChatBridge Action (or '-' for stdin).")

    p_exec = sub.add_parser("apply", help="Preview, interactively prompt y/N in terminal, and execute if approved.")
    p_exec.add_argument("action_file", help="Path to JSON file containing a ChatBridge Action.")
    p_exec.add_argument(
        "--approve-hash",
        default=None,
        help="Non-interactive approval: execute only if canonical SHA-256 matches this preview_hash.",
    )

    sub.add_parser("ai-setup", help="Print dynamic Copy AI Setup prompt for a new Chat-only AI session.")
    sub.add_parser("handoff", help="Print dynamic Copy Developer Handoff prompt.")
    sub.add_parser("history", help="List recent executed action batches.")

    p_rb = sub.add_parser("rollback", help="Roll back the latest (or specified) write_file batch.")
    p_rb.add_argument("--batch-id", default=None, help="Specific batch_id from history.")

    return parser


def _read_input_arg(path_arg: str) -> str:
    if path_arg == "-":
        return sys.stdin.read()
    return Path(path_arg).read_text(encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_cli()
    args = parser.parse_args(argv)
    bridge = ChatBridge(Path(args.workspace))

    try:
        if args.subcommand == "preview":
            raw = _read_input_arg(args.action_file)
            prev = bridge.preview(raw)
            print(json.dumps(prev, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "apply":
            raw = _read_input_arg(args.action_file)
            prev = bridge.preview(raw)
            if args.approve_hash:
                if args.approve_hash != prev["preview_hash"]:
                    raise ChatBridgeError(
                        f"--approve-hash mismatch: expected {prev['preview_hash']}, got {args.approve_hash}"
                    )
            else:
                print(f"Action ID: {prev['action']['id']} | Preview Hash: {prev['preview_hash']}")
                for sp in prev["step_previews"]:
                    print(f"\n--- Step {sp['step']} [{sp['type']}] ---")
                    if sp["type"] == "write_file":
                        print(f"{sp['operation']} {sp['path']} ({sp['new_bytes']} bytes)")
                        print(sp["diff"])
                    elif sp["type"] == "run":
                        print(f"COMMAND: {sp['command']} (timeout={sp['timeout_seconds']}s)")
                        print(f"WARNING: {sp['warning']}")
                    elif sp["type"] == "read_file":
                        print(f"READ: {sp['path']} (exists={sp['exists']}, size={sp['size_bytes']})")
                answer = input("\nApprove and execute locally? [y/N]: ").strip().lower()
                if answer not in ("y", "yes"):
                    rej = bridge.reject(prev["preview_hash"])
                    print(rej["result_text"])
                    return 0

            outcome = bridge.approve_and_execute(prev["preview_hash"], raw_text=raw)
            print(outcome["result_text"])
            return 0 if outcome["status"] == "success" else 1

        if args.subcommand == "ai-setup":
            print(bridge.generate_ai_setup())
            return 0

        if args.subcommand == "handoff":
            print(bridge.generate_developer_handoff())
            return 0

        if args.subcommand == "history":
            print(json.dumps(bridge.list_history(), ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "rollback":
            out = bridge.rollback_batch(args.batch_id)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

    except ChatBridgeError as exc:
        print(f"ChatBridge validation error: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
