# ChatBridge Project Memory

## What ChatBridge Is

ChatBridge is a zero-dependency, localhost human-approval execution bridge for **Chat-only AI** (web chat interfaces without local filesystem access, terminal access, MCP, IDE extensions, or LLM API keys).

It gives a plain chat AI a safe, deterministic coding-agent loop on machines where **only Python 3.9+ standard library** can be assumed:

```text
AI proposes JSON Action -> Human previews diff/command in localhost UI -> Human Approves or Rejects -> ChatBridge executes locally -> ChatBridge formats [CHATBRIDGE_RESULT] -> Human pastes back to AI
```

## Core Principles

1. **AI proposes. Human approves. ChatBridge executes. ChatBridge returns evidence. AI continues.**
2. **Zero external runtime assumptions**: Python 3.9+ stdlib only (`pathlib`, `subprocess`, `json`, `difflib`, `hashlib`, `http.server`, `webbrowser`). Never require Node.js, Git, Docker, admin privileges, MCP, `pip install`, or LLM API keys.
3. **Evidence-only truth**: An AI must never assume a local action succeeded until the user pastes back a `[CHATBRIDGE_RESULT]` block.
4. **Small Core, Pluggable Context Adapters**: Keep the core protocol strictly at three actions (`read_file`, `write_file`, `run`). Domain inspections (Excel workbooks, SQLite databases, CSV profiling) belong in optional Context Adapter scripts executed via `run` after probing installed packages.
5. **Preview Never Executes**: Parsing and previewing must have zero side effects. Approval binds to the SHA-256 hash of the exact previewed payload so nothing executes unreviewed.
