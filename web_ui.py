#!/usr/bin/env python3
"""Localhost Browser UI for ChatBridge (Python stdlib http.server + HTML/CSS/JS).

Binds strictly to 127.0.0.1 by default. Zero Node.js or external frontend dependencies.
"""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from chatbridge import ChatBridge, ChatBridgeError

UI_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>ChatBridge · Local Approval Console</title>
  <style>
    :root {
      --bg: #0f1419;
      --panel: #161d26;
      --panel-alt: #1d2632;
      --border: #2c3849;
      --text: #e6edf3;
      --muted: #8b9bb0;
      --accent: #3b82f6;
      --accent-hover: #2563eb;
      --green: #10b981;
      --green-bg: rgba(16, 185, 129, 0.14);
      --red: #ef4444;
      --red-bg: rgba(239, 68, 68, 0.14);
      --amber: #f59e0b;
      --amber-bg: rgba(245, 158, 11, 0.14);
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
      --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: var(--sans);
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 24px;
      background: var(--panel);
      border-bottom: 1px solid var(--border);
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .brand h1 {
      margin: 0;
      font-size: 18px;
      font-weight: 700;
      letter-spacing: -0.01em;
    }
    .badge {
      font-family: var(--mono);
      font-size: 12px;
      padding: 2px 8px;
      border-radius: 999px;
      background: var(--panel-alt);
      border: 1px solid var(--border);
      color: var(--muted);
    }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    button {
      cursor: pointer;
      font-family: var(--sans);
      font-size: 13px;
      font-weight: 600;
      padding: 7px 13px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--panel-alt);
      color: var(--text);
      transition: background 0.15s, border-color 0.15s, opacity 0.15s;
    }
    button:hover:not(:disabled) {
      border-color: #4b5d78;
      background: #253040;
    }
    button:disabled {
      opacity: 0.45;
      cursor: not-allowed;
    }
    button.primary {
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }
    button.primary:hover:not(:disabled) { background: var(--accent-hover); }
    button.approve {
      background: var(--green);
      border-color: var(--green);
      color: #062218;
    }
    button.reject {
      background: transparent;
      border-color: var(--red);
      color: #fca5a5;
    }
    button.reject:hover:not(:disabled) { background: var(--red-bg); }
    main {
      max-width: 1360px;
      margin: 0 auto;
      padding: 20px 24px 40px;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 20px;
    }
    @media (max-width: 980px) {
      main { grid-template-columns: 1fr; }
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }
    .card-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }
    .card-header h2 {
      margin: 0;
      font-size: 14px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
    }
    textarea {
      width: 100%;
      min-height: 230px;
      resize: vertical;
      padding: 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #0b0f14;
      color: var(--text);
      font-family: var(--mono);
      font-size: 12.5px;
      line-height: 1.45;
    }
    textarea:focus {
      outline: none;
      border-color: var(--accent);
    }
    .status-bar {
      font-size: 13px;
      padding: 9px 12px;
      border-radius: 6px;
      display: none;
    }
    .status-bar.info { display: block; background: var(--panel-alt); color: var(--text); border: 1px solid var(--border); }
    .status-bar.ok { display: block; background: var(--green-bg); color: #6ee7b7; border: 1px solid rgba(16,185,129,0.35); }
    .status-bar.err { display: block; background: var(--red-bg); color: #fca5a5; border: 1px solid rgba(239,68,68,0.35); }
    .step-box {
      border: 1px solid var(--border);
      border-radius: 8px;
      background: #0b0f14;
      overflow: hidden;
      margin-bottom: 10px;
    }
    .step-head {
      padding: 8px 12px;
      background: var(--panel-alt);
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-family: var(--mono);
      font-size: 12px;
    }
    .step-body {
      padding: 10px 12px;
      font-family: var(--mono);
      font-size: 12px;
      overflow-x: auto;
    }
    .warn-banner {
      margin-top: 8px;
      padding: 8px 10px;
      border-radius: 6px;
      background: var(--amber-bg);
      border: 1px solid rgba(245, 158, 11, 0.4);
      color: #fcd34d;
      font-size: 12px;
    }
    pre.diff {
      margin: 0;
      white-space: pre;
      font-family: var(--mono);
      font-size: 12px;
    }
    .diff-add { color: #6ee7b7; }
    .diff-del { color: #fca5a5; }
    .diff-hunk { color: #93c5fd; }
    .empty-hint {
      color: var(--muted);
      font-size: 13px;
      padding: 18px 8px;
      text-align: center;
      border: 1px dashed var(--border);
      border-radius: 8px;
    }
    .history-list {
      display: flex;
      flex-direction: column;
      gap: 6px;
      max-height: 200px;
      overflow-y: auto;
      font-size: 12px;
      font-family: var(--mono);
    }
    .history-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 6px 10px;
      border-radius: 6px;
      background: #0b0f14;
      border: 1px solid var(--border);
    }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <h1>ChatBridge</h1>
      <span class="badge" id="meta-workspace">workspace: ...</span>
      <span class="badge" id="meta-proto">protocol 0.1</span>
      <span class="badge">127.0.0.1 only</span>
    </div>
    <div class="toolbar">
      <button id="btn-copy-setup" title="Copy concise Level-1 bootstrap prompt for a new Chat-only AI session">Copy AI Setup</button>
      <button id="btn-copy-handoff" title="Copy full project memory + roadmap handoff for developing ChatBridge">Copy Developer Handoff</button>
      <button id="btn-rollback" title="Restore files modified or created by the most recent write_file batch">Rollback Last Write</button>
    </div>
  </header>

  <main>
    <section class="card">
      <div class="card-header">
        <h2>1 · Paste AI Action</h2>
        <div style="display:flex; gap:8px;">
          <button id="btn-sample">Load Sample</button>
          <button id="btn-clear">Clear</button>
          <button class="primary" id="btn-preview">Preview Action</button>
        </div>
      </div>
      <textarea id="action-input" spellcheck="false" placeholder='Paste ChatBridge JSON Action (or ```json ... ``` block from AI) here, then click "Preview Action".'></textarea>
      <div id="status-msg" class="status-bar"></div>

      <div class="card-header" style="margin-top:6px;">
        <h2>2 · Human Review Panel</h2>
        <div style="display:flex; gap:8px;">
          <button class="reject" id="btn-reject" disabled>Reject</button>
          <button class="approve" id="btn-approve" disabled>Approve &amp; Execute</button>
        </div>
      </div>
      <div id="review-container">
        <div class="empty-hint">No action previewed yet. Preview never executes commands or modifies files.</div>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <h2>3 · Structured Result for AI</h2>
        <button class="primary" id="btn-copy-result" disabled>Copy Result for AI</button>
      </div>
      <textarea id="result-output" readonly spellcheck="false" placeholder="[CHATBRIDGE_RESULT] will appear here after execution or rejection. Copy and paste it back to your AI chat."></textarea>

      <div class="card-header" style="margin-top:6px;">
        <h2>Recent Local History</h2>
        <button id="btn-refresh-history">Refresh</button>
      </div>
      <div id="history-container" class="history-list">
        <div class="empty-hint">No actions executed in this workspace yet.</div>
      </div>
    </section>
  </main>

  <script>
    let currentPreviewHash = null;

    const actionInput = document.getElementById("action-input");
    const reviewContainer = document.getElementById("review-container");
    const resultOutput = document.getElementById("result-output");
    const statusMsg = document.getElementById("status-msg");
    const btnPreview = document.getElementById("btn-preview");
    const btnApprove = document.getElementById("btn-approve");
    const btnReject = document.getElementById("btn-reject");
    const btnCopyResult = document.getElementById("btn-copy-result");

    function setStatus(text, kind = "info") {
      statusMsg.className = "status-bar " + kind;
      statusMsg.textContent = text;
    }

    function invalidatePreview(reason) {
      if (currentPreviewHash) {
        currentPreviewHash = null;
        btnApprove.disabled = true;
        btnReject.disabled = true;
        if (reason) setStatus(reason, "info");
      }
    }

    actionInput.addEventListener("input", () => {
      invalidatePreview("Input changed — click Preview Action again before approving.");
    });

    async function api(path, method = "GET", body = null) {
      const opts = { method, headers: { "Content-Type": "application/json" } };
      if (body !== null) opts.body = JSON.stringify(body);
      const res = await fetch(path, opts);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
      return data;
    }

    function escapeHtml(str) {
      return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
    }

    function formatDiffHtml(diffText) {
      return diffText.split("\n").map(line => {
        const esc = escapeHtml(line);
        if (line.startsWith("+++") || line.startsWith("---")) return `<span class="diff-hunk">${esc}</span>`;
        if (line.startsWith("@@")) return `<span class="diff-hunk">${esc}</span>`;
        if (line.startsWith("+")) return `<span class="diff-add">${esc}</span>`;
        if (line.startsWith("-")) return `<span class="diff-del">${esc}</span>`;
        return esc;
      }).join("\n");
    }

    function renderPreview(data) {
      currentPreviewHash = data.preview_hash;
      btnApprove.disabled = false;
      btnReject.disabled = false;

      const headerInfo = `<div style="font-size:12px; color:var(--muted); margin-bottom:8px; font-family:var(--mono);">
        id: <strong>${escapeHtml(data.action.id)}</strong> · stop_on_error: ${data.action.stop_on_error} · sha256: ${data.preview_hash.slice(0, 12)}…
      </div>`;

      const boxes = data.step_previews.map(sp => {
        let inner = "";
        if (sp.type === "read_file") {
          inner = `<div>Path: <strong>${escapeHtml(sp.path)}</strong> (exists: ${sp.exists}, size: ${sp.size_bytes ?? "N/A"} B, limit: ${sp.max_bytes} B)</div>`;
        } else if (sp.type === "write_file") {
          inner = `<div style="margin-bottom:6px;"><strong>${escapeHtml(sp.operation)}</strong> <code>${escapeHtml(sp.path)}</code> (${sp.new_bytes} bytes)</div>
                   <pre class="diff">${formatDiffHtml(sp.diff)}</pre>`;
        } else if (sp.type === "run") {
          inner = `<div>Command: <strong>${escapeHtml(sp.command)}</strong></div>
                   <div>Timeout: ${sp.timeout_seconds}s</div>`;
        }
        const warn = sp.warning ? `<div class="warn-banner">⚠ ${escapeHtml(sp.warning)}</div>` : "";
        return `<div class="step-box">
          <div class="step-head"><span>Step ${sp.step} · ${escapeHtml(sp.type)}</span></div>
          <div class="step-body">${inner}${warn}</div>
        </div>`;
      }).join("");

      reviewContainer.innerHTML = headerInfo + boxes;
      setStatus("Preview ready. Review every diff and command carefully before clicking Approve & Execute.", "info");
    }

    btnPreview.addEventListener("click", async () => {
      try {
        const data = await api("/api/preview", "POST", { raw_text: actionInput.value });
        renderPreview(data);
      } catch (err) {
        invalidatePreview();
        reviewContainer.innerHTML = `<div class="empty-hint">Preview validation failed.</div>`;
        setStatus(err.message, "err");
      }
    });

    btnApprove.addEventListener("click", async () => {
      if (!currentPreviewHash) return;
      btnApprove.disabled = true;
      btnReject.disabled = true;
      setStatus("Executing approved action locally...", "info");
      try {
        const data = await api("/api/approve", "POST", {
          preview_hash: currentPreviewHash,
          raw_text: actionInput.value
        });
        currentPreviewHash = null;
        resultOutput.value = data.result_text;
        btnCopyResult.disabled = false;
        setStatus(`Executed '${data.action_id}' (${data.status}). Copy Result and paste back to AI.`, data.status === "success" ? "ok" : "err");
        await loadHistory();
      } catch (err) {
        setStatus(err.message, "err");
      }
    });

    btnReject.addEventListener("click", async () => {
      if (!currentPreviewHash) return;
      try {
        const data = await api("/api/reject", "POST", { preview_hash: currentPreviewHash });
        currentPreviewHash = null;
        btnApprove.disabled = true;
        btnReject.disabled = true;
        reviewContainer.innerHTML = `<div class="empty-hint">Action rejected with zero side effects.</div>`;
        resultOutput.value = data.result_text;
        btnCopyResult.disabled = false;
        setStatus(`Rejected '${data.action_id}'. Zero files or commands were touched.`, "info");
      } catch (err) {
        setStatus(err.message, "err");
      }
    });

    async function copyToClipboard(text, label) {
      await navigator.clipboard.writeText(text);
      setStatus(`${label} copied to clipboard.`, "ok");
    }

    btnCopyResult.addEventListener("click", () => copyToClipboard(resultOutput.value, "CHATBRIDGE_RESULT"));

    document.getElementById("btn-copy-setup").addEventListener("click", async () => {
      try {
        const data = await api("/api/ai-setup");
        resultOutput.value = data.prompt;
        btnCopyResult.disabled = false;
        await copyToClipboard(data.prompt, "AI Setup prompt");
      } catch (err) {
        setStatus(err.message, "err");
      }
    });

    document.getElementById("btn-copy-handoff").addEventListener("click", async () => {
      try {
        const data = await api("/api/handoff");
        resultOutput.value = data.prompt;
        btnCopyResult.disabled = false;
        await copyToClipboard(data.prompt, "Developer Handoff prompt");
      } catch (err) {
        setStatus(err.message, "err");
      }
    });

    document.getElementById("btn-rollback").addEventListener("click", async () => {
      if (!confirm("Roll back the most recent write_file batch in this workspace?")) return;
      try {
        const data = await api("/api/rollback", "POST", {});
        setStatus(`Rolled back batch ${data.batch_id} (${data.restored.length} file(s) restored).`, "ok");
        await loadHistory();
      } catch (err) {
        setStatus(err.message, "err");
      }
    });

    document.getElementById("btn-sample").addEventListener("click", () => {
      actionInput.value = JSON.stringify({
        protocol_version: "0.1",
        id: "inspect-readme-and-python",
        stop_on_error: true,
        steps: [
          { type: "read_file", path: "README.md" },
          { type: "run", command: "python --version", timeout_seconds: 15 }
        ]
      }, null, 2);
      invalidatePreview("Sample loaded — click Preview Action.");
    });

    document.getElementById("btn-clear").addEventListener("click", () => {
      actionInput.value = "";
      invalidatePreview();
      reviewContainer.innerHTML = `<div class="empty-hint">Cleared.</div>`;
    });

    async function loadHistory() {
      try {
        const data = await api("/api/history");
        const container = document.getElementById("history-container");
        if (!data.history.length) {
          container.innerHTML = `<div class="empty-hint">No actions executed in this workspace yet.</div>`;
          return;
        }
        container.innerHTML = data.history.map(item => `
          <div class="history-item">
            <span>${escapeHtml(item.action_id)} · <strong>${escapeHtml(item.status)}</strong> (${item.step_count} step${item.step_count === 1 ? "" : "s"})</span>
            <span style="color:var(--muted);">${escapeHtml(item.executed_at || "")}${item.rolled_back ? " [rolled back]" : ""}</span>
          </div>
        `).join("");
      } catch (_) {}
    }

    document.getElementById("btn-refresh-history").addEventListener("click", loadHistory);

    (async function init() {
      try {
        const info = await api("/api/status");
        document.getElementById("meta-workspace").textContent = "workspace: " + info.runtime.workspace_name;
        document.getElementById("meta-proto").textContent = "protocol " + info.protocol_version;
        await loadHistory();
      } catch (err) {
        setStatus("Failed to load server status: " + err.message, "err");
      }
    })();
  </script>
</body>
</html>
"""


class ChatBridgeHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding a thread-safe ChatBridge instance."""

    def __init__(self, server_address: Tuple[str, int], bridge: ChatBridge) -> None:
        super().__init__(server_address, ChatBridgeRequestHandler)
        self.bridge = bridge
        self.lock = threading.Lock()


class ChatBridgeRequestHandler(BaseHTTPRequestHandler):
    server: ChatBridgeHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep console quiet during normal UI polling and unit tests
        return

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 5 * 1024 * 1024:
            raise ChatBridgeError("Request payload exceeds 5 MB limit.")
        raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ChatBridgeError(f"Invalid HTTP JSON body: {exc.msg}") from exc
        if not isinstance(parsed, dict):
            raise ChatBridgeError("HTTP JSON body must be an object.")
        return parsed

    def do_GET(self) -> None:
        route = urlparse(self.path).path
        bridge = self.server.bridge

        if route == "/":
            body = UI_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if route == "/api/status":
            proto = bridge.load_protocol()
            state = bridge.load_state()
            self._send_json(
                HTTPStatus.OK,
                {
                    "version": state.get("version", "0.1.0"),
                    "protocol_version": proto.get("protocol_version", "0.1"),
                    "runtime": bridge.runtime_summary(),
                },
            )
            return

        if route == "/api/ai-setup":
            self._send_json(HTTPStatus.OK, {"prompt": bridge.generate_ai_setup()})
            return

        if route == "/api/handoff":
            self._send_json(HTTPStatus.OK, {"prompt": bridge.generate_developer_handoff()})
            return

        if route == "/api/history":
            self._send_json(HTTPStatus.OK, {"history": bridge.list_history()})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {route}"})

    def do_POST(self) -> None:
        route = urlparse(self.path).path
        bridge = self.server.bridge

        try:
            body = self._read_json_body()
            with self.server.lock:
                if route == "/api/preview":
                    res = bridge.preview(str(body.get("raw_text", "")))
                    self._send_json(HTTPStatus.OK, res)
                    return

                if route == "/api/approve":
                    preview_hash = str(body.get("preview_hash", ""))
                    raw_text: Optional[str] = body.get("raw_text")
                    res = bridge.approve_and_execute(preview_hash, raw_text=raw_text)
                    self._send_json(HTTPStatus.OK, res)
                    return

                if route == "/api/reject":
                    preview_hash = str(body.get("preview_hash", ""))
                    res = bridge.reject(preview_hash)
                    self._send_json(HTTPStatus.OK, res)
                    return

                if route == "/api/rollback":
                    batch_id = body.get("batch_id")
                    res = bridge.rollback_batch(batch_id=batch_id)
                    self._send_json(HTTPStatus.OK, res)
                    return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {route}"})
        except ChatBridgeError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


def create_server(
    workspace: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ChatBridgeHTTPServer:
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Security policy: ChatBridge Browser UI may only bind to localhost (127.0.0.1).")
    bridge = ChatBridge(workspace)
    return ChatBridgeHTTPServer((host, port), bridge)


if __name__ == "__main__":
    srv = create_server(Path(".").resolve(), host="127.0.0.1", port=8765)
    actual_host, actual_port = srv.server_address[:2]
    print(f"ChatBridge UI listening on http://{actual_host}:{actual_port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()
