# ChatBridge Roadmap

## Validated Capabilities (v0.1.0)

- [x] Python 3.9+ pure stdlib core (`chatbridge.py`) with `protocol.json` as single source of truth
- [x] Three core actions: `read_file` (UTF-8, size cap), `write_file` (unified diff preview + automatic pre-write backup), `run` (timeout + exit_code/stdout/stderr capture)
- [x] Strict safety gates: workspace boundary resolution (`Path.resolve()`), sensitive-file blocklist, `Preview -> Approve/Reject` SHA-256 token verification, one-click rollback of latest write batch
- [x] Localhost Browser UI (`web_ui.py` + `start_chatbridge.py` on `127.0.0.1:8765`) with fenced-JSON extraction, unified diff viewer, command warning banner, and one-click `Copy Result for AI`
- [x] Session continuity: dynamic `Copy AI Setup` (Level 1 minimal context) and `Copy Developer Handoff` (full project memory + roadmap + recent changelog)
- [x] Context Adapters: `scripts/inspect_env.py` (runtime & optional package probe) and `scripts/inspect_excel.py` (controlled text summary when `openpyxl` is present, with pure-stdlib `.xlsx` ZIP/XML fallback)

## Next Priorities

- **P0**: Collect real-world Blind Session Test transcripts across web chat models (ChatGPT, Claude Web, DeepSeek Web, M365 Copilot Chat) and refine prompt compactness if any model drifts from JSON schema.
- **P1**: Optional SQLite & CSV Context Adapters (`scripts/inspect_sqlite.py`, `scripts/inspect_csv.py`) using Python stdlib `sqlite3` and `csv`.
- **P2**: Optional line-range `read_file` (`start_line` / `end_line`) if large-file workflows hit the 200 KB UTF-8 cap frequently (only after real dogfooding evidence).

## Exit Criteria for v0.1.x

1. `python -m unittest discover -s tests -v` passes 100% with zero third-party packages.
2. Blind Session Test A (`Copy AI Setup` -> analyze workspace) and Test B (`Copy Developer Handoff` -> continue developing ChatBridge) succeed in fresh chat windows without prior conversation history.
