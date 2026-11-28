# ChatBridge Changelog

## [0.1.0] - 2026-11-28

### Added
- Core protocol `0.1` (`read_file`, `write_file`, `run`) driven by `.chatbridge/protocol.json`.
- Safe `Paste -> Parse -> Preview -> Approve/Reject -> Execute -> Result` state machine with SHA-256 preview-to-execute hash validation, workspace path containment, sensitive-file protection, execution history, and automatic file backup + rollback.
- Localhost Browser UI (`web_ui.py` & `start_chatbridge.py` bound strictly to `127.0.0.1`) with unified diff rendering and one-click `Copy Result for AI`, `Copy AI Setup`, and `Copy Developer Handoff`.
- Context Adapters (`scripts/inspect_env.py` and `scripts/inspect_excel.py` supporting `openpyxl` rich inspection plus pure-stdlib `.xlsx` XML fallback).
- Agent Skill packaging (`SKILL.md`, `prompts/bootstrap-from-zero.md`, `references/`).

### Learned
- **CLI multi-line paste (`END` sentinel) has too much friction** for multi-step loops and quotes/newlines; moving to a localhost `http.server` Browser UI eliminates copy/paste escaping bugs without requiring Node.js.
- **Chat models often wrap JSON in Markdown code fences (` ```json ... ``` `) or add commentary**: the parser must deterministically extract a single fenced `[CHATBRIDGE_ACTION]` / JSON block while still rejecting ambiguous payloads.
- **Never read files via `run` (`python -c "Path(...).read_text()"`)**: a dedicated `read_file` action gives clean UTF-8 validation, size caps, and zero shell-execution risk during exploration.
- **Keep Level 1 AI Setup short**: dumping full `ROADMAP.md` and `CHANGELOG.md` into normal user task sessions wastes context tokens; reserve full memory assembly for `Developer Handoff`.
