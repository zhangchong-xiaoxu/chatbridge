#!/usr/bin/env python3
"""Deterministic pure-stdlib unit tests for ChatBridge Core, Browser UI HTTP API, and Context Adapters."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from chatbridge import ChatBridge, ChatBridgeError, extract_json_text
from scripts.inspect_env import probe_environment
from scripts.inspect_excel import inspect_workbook
from web_ui import create_server


def _write_minimal_xlsx(target: Path) -> None:
    """Create a valid minimal .xlsx ZIP archive using pure Python stdlib for zero-dependency testing."""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>"""
    wb_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""
    workbook = """<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Sales" sheetId="1" r:id="rId1"/>
  </sheets>
</workbook>"""
    shared_strings = """<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">
  <si><t>Region</t></si>
  <si><t>Amount</t></si>
  <si><t>North</t></si>
  <si><t>South</t></si>
</sst>"""
    sheet1 = """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <dimension ref="A1:B4"/>
  <sheetData>
    <row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>
    <row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>120</v></c></row>
    <row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3"><v>80</v></c></row>
    <row r="4"><c r="A4" t="inlineStr"><is><t>Total</t></is></c><c r="B4"><f>SUM(B2:B3)</f><v>200</v></c></row>
  </sheetData>
</worksheet>"""
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/sharedStrings.xml", shared_strings)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)


class ChatBridgeCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        self.bridge = ChatBridge(self.ws, engine_root=REPO_ROOT)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_extract_fenced_and_tagged_json(self) -> None:
        wrapped = (
            "Here is the next step:\n```json\n"
            '{"protocol_version":"0.1","id":"step-1","steps":[{"type":"read_file","path":"a.txt"}]}\n'
            "```\nPaste the result back."
        )
        extracted = json.loads(extract_json_text(wrapped))
        self.assertEqual(extracted["id"], "step-1")

        tagged = (
            "[CHATBRIDGE_ACTION]\n"
            '{"protocol_version":"0.1","id":"step-2","steps":[{"type":"read_file","path":"b.txt"}]}\n'
            "[/CHATBRIDGE_ACTION]"
        )
        self.assertEqual(json.loads(extract_json_text(tagged))["id"], "step-2")

    def test_preview_reject_has_zero_side_effects(self) -> None:
        payload = json.dumps(
            {
                "protocol_version": "0.1",
                "id": "create-and-run",
                "steps": [
                    {"type": "write_file", "path": "demo/hello.py", "content": "print('hi')\n"},
                    {"type": "run", "command": f'"{sys.executable}" demo/hello.py'},
                ],
            }
        )
        prev = self.bridge.preview(payload)
        self.assertFalse((self.ws / "demo" / "hello.py").exists())
        self.assertEqual(prev["step_previews"][0]["operation"], "CREATE")

        rej = self.bridge.reject(prev["preview_hash"])
        self.assertEqual(rej["status"], "rejected")
        self.assertFalse((self.ws / "demo" / "hello.py").exists())
        self.assertIn("[CHATBRIDGE_RESULT]", rej["result_text"])

    def test_preview_hash_lock_blocks_tampered_payload(self) -> None:
        original = json.dumps(
            {
                "protocol_version": "0.1",
                "id": "safe-write",
                "steps": [{"type": "write_file", "path": "note.txt", "content": "v1\n"}],
            }
        )
        tampered = json.dumps(
            {
                "protocol_version": "0.1",
                "id": "safe-write",
                "steps": [{"type": "write_file", "path": "note.txt", "content": "TAMPERED\n"}],
            }
        )
        prev = self.bridge.preview(original)
        with self.assertRaises(ChatBridgeError):
            self.bridge.approve_and_execute(prev["preview_hash"], raw_text=tampered)
        self.assertFalse((self.ws / "note.txt").exists())

    def test_approve_executes_and_supports_backup_rollback(self) -> None:
        (self.ws / "existing.txt").write_text("before\n", encoding="utf-8")
        action = json.dumps(
            {
                "protocol_version": "0.1",
                "id": "modify-and-create",
                "steps": [
                    {"type": "write_file", "path": "existing.txt", "content": "after\n"},
                    {"type": "write_file", "path": "created.py", "content": "print(6 * 7)\n"},
                    {"type": "run", "command": f'"{sys.executable}" created.py', "timeout_seconds": 15},
                    {"type": "read_file", "path": "existing.txt"},
                ],
            }
        )
        prev = self.bridge.preview(action)
        self.assertEqual(prev["step_previews"][0]["operation"], "MODIFY")
        self.assertIn("-before", prev["step_previews"][0]["diff"])
        self.assertIn("+after", prev["step_previews"][0]["diff"])

        out = self.bridge.approve_and_execute(prev["preview_hash"], raw_text=action)
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["steps"][2]["stdout"].strip(), "42")
        self.assertEqual(out["steps"][3]["content"], "after\n")
        self.assertTrue((self.ws / "created.py").is_file())

        rb = self.bridge.rollback_batch()
        self.assertEqual(rb["status"], "rolled_back")
        self.assertEqual((self.ws / "existing.txt").read_text(encoding="utf-8"), "before\n")
        self.assertFalse((self.ws / "created.py").exists())

    def test_workspace_boundary_and_sensitive_file_policy(self) -> None:
        bad_paths = [
            "../outside.txt",
            "../../etc/passwd",
            "/abs/path.txt",
            ".env",
            ".env.production",
            "keys/id_rsa",
            "config/env_config.yaml",
            "certs/server.pem",
        ]
        for bad in bad_paths:
            payload = json.dumps(
                {
                    "protocol_version": "0.1",
                    "id": "boundary-check",
                    "steps": [{"type": "read_file", "path": bad}],
                }
            )
            with self.assertRaises(ChatBridgeError, msg=f"Expected rejection for path={bad!r}"):
                self.bridge.preview(payload)

    def test_stop_on_error_skips_subsequent_steps(self) -> None:
        payload = json.dumps(
            {
                "protocol_version": "0.1",
                "id": "debug-loop",
                "stop_on_error": True,
                "steps": [
                    {"type": "run", "command": f'"{sys.executable}" -c "import sys; sys.exit(3)"'},
                    {"type": "write_file", "path": "should_not_exist.txt", "content": "nope"},
                ],
            }
        )
        prev = self.bridge.preview(payload)
        out = self.bridge.approve_and_execute(prev["preview_hash"], raw_text=payload)
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["steps"][0]["exit_code"], 3)
        self.assertEqual(out["steps"][1]["status"], "skipped")
        self.assertFalse((self.ws / "should_not_exist.txt").exists())

    def test_dynamic_ai_setup_and_developer_handoff(self) -> None:
        (self.ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        setup_text = self.bridge.generate_ai_setup()
        self.assertIn("protocol_version", setup_text)
        self.assertIn("app.py", setup_text)
        self.assertNotIn("Learned:", setup_text)

        handoff_text = self.bridge.generate_developer_handoff()
        self.assertIn("Developer Handoff", handoff_text)
        self.assertIn("ROADMAP", handoff_text)
        self.assertIn("Learned", handoff_text)


class WebUIServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        self.server = create_server(self.ws, host="127.0.0.1", port=0)
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _http_json(self, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_non_localhost_binding_rejected(self) -> None:
        with self.assertRaises(ValueError):
            create_server(self.ws, host="0.0.0.0", port=0)

    def test_http_preview_approve_and_setup_endpoints(self) -> None:
        with urllib.request.urlopen(self.base_url + "/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("Copy Result for AI", html)

        status_code, setup_data = self._http_json("/api/ai-setup")
        self.assertEqual(status_code, 200)
        self.assertIn("ChatBridge AI Session Setup", setup_data["prompt"])

        raw_action = json.dumps(
            {
                "protocol_version": "0.1",
                "id": "http-e2e",
                "steps": [{"type": "write_file", "path": "hello.txt", "content": "from web ui\n"}],
            }
        )
        code, prev = self._http_json("/api/preview", "POST", {"raw_text": raw_action})
        self.assertEqual(code, 200)
        self.assertFalse((self.ws / "hello.txt").exists())

        code, approved = self._http_json(
            "/api/approve",
            "POST",
            {"preview_hash": prev["preview_hash"], "raw_text": raw_action},
        )
        self.assertEqual(code, 200)
        self.assertEqual(approved["status"], "success")
        self.assertEqual((self.ws / "hello.txt").read_text(encoding="utf-8"), "from web ui\n")


class ContextAdapterTests(unittest.TestCase):
    def test_env_probe_returns_structured_json(self) -> None:
        info = probe_environment(["json", "definitely_nonexistent_pkg_xyz"])
        self.assertTrue(info["optional_python_packages"]["json"])
        self.assertFalse(info["optional_python_packages"]["definitely_nonexistent_pkg_xyz"])

    def test_excel_stdlib_adapter_reads_sheets_headers_and_formulas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xlsx_path = Path(tmp) / "sample.xlsx"
            _write_minimal_xlsx(xlsx_path)
            report = inspect_workbook(xlsx_path, sample_rows=5, force_stdlib=True)
            self.assertEqual(report["engine"], "python_stdlib_xlsx_xml")
            self.assertEqual(report["sheet_count"], 1)
            sheet = report["sheets"][0]
            self.assertEqual(sheet["name"], "Sales")
            self.assertEqual(sheet["headers"], ["Region", "Amount"])
            self.assertEqual(sheet["formulas_sample"], [{"cell": "B4", "formula": "=SUM(B2:B3)"}])


if __name__ == "__main__":
    unittest.main()
