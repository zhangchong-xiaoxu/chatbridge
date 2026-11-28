#!/usr/bin/env python3
"""Context Adapter: Turn a binary .xlsx Excel workbook into controlled text/JSON context.

Follows ChatBridge's Context Adapter principle:
  - Keeps Excel logic out of ChatBridge Core (`read_file` / `write_file` / `run`).
  - Probes `openpyxl` first for full inspection (sheets, dimensions, headers, sample rows,
    null counts, categorical counts, formulas, merged ranges, hidden sheets, freeze panes, auto-filters).
  - Falls back cleanly to Python's built-in `zipfile` + `xml.etree.ElementTree` when `openpyxl`
    is not installed, so constrained environments still get sheet names, headers, sample rows, and formulas.
  - Strictly read-only: never mutates the input workbook.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional


def _has_openpyxl() -> bool:
    try:
        return importlib.util.find_spec("openpyxl") is not None
    except (ImportError, ValueError):
        return False


def _summarize_rows(
    headers: List[str],
    data_rows: List[List[Any]],
    sample_rows: int,
) -> Dict[str, Any]:
    col_count = max([len(headers)] + [len(r) for r in data_rows] + [0])
    norm_headers = [
        (str(headers[i]).strip() if i < len(headers) and headers[i] is not None else f"col_{i+1}")
        for i in range(col_count)
    ]

    null_counts: Dict[str, int] = {h: 0 for h in norm_headers}
    cat_counters: Dict[str, Counter[str]] = {h: Counter() for h in norm_headers}

    for row in data_rows:
        for idx, h in enumerate(norm_headers):
            val = row[idx] if idx < len(row) else None
            if val is None or (isinstance(val, str) and val.strip() == ""):
                null_counts[h] += 1
            else:
                sval = str(val)
                if len(sval) <= 80:
                    cat_counters[h][sval] += 1

    categorical_top: Dict[str, Dict[str, int]] = {}
    for h, cnt in cat_counters.items():
        if 0 < len(cnt) <= 20:
            categorical_top[h] = dict(cnt.most_common(5))

    return {
        "headers": norm_headers,
        "data_row_count": len(data_rows),
        "sample_rows": data_rows[:sample_rows],
        "null_counts": null_counts,
        "categorical_value_counts": categorical_top,
    }


def inspect_with_openpyxl(path: Path, sample_rows: int, max_scan_rows: int) -> Dict[str, Any]:
    import openpyxl  # type: ignore

    wb = openpyxl.load_workbook(filename=str(path), data_only=False, read_only=False)
    sheets_out: List[Dict[str, Any]] = []

    for name in wb.sheetnames:
        ws = wb[name]
        rows_raw: List[List[Any]] = []
        formulas: List[Dict[str, str]] = []

        for r_idx, row in enumerate(ws.iter_rows(values_only=False), start=1):
            if r_idx > max_scan_rows:
                break
            vals: List[Any] = []
            for cell in row:
                v = cell.value
                if isinstance(v, str) and v.startswith("=") and len(formulas) < 30:
                    formulas.append({"cell": cell.coordinate, "formula": v})
                vals.append(v if isinstance(v, (int, float, bool, str)) or v is None else str(v))
            rows_raw.append(vals)

        headers = [str(x) if x is not None else "" for x in rows_raw[0]] if rows_raw else []
        data_rows = rows_raw[1:] if len(rows_raw) > 1 else []
        summary = _summarize_rows(headers, data_rows, sample_rows=sample_rows)

        sheets_out.append(
            {
                "name": name,
                "sheet_state": ws.sheet_state,
                "hidden": ws.sheet_state != "visible",
                "dimensions": ws.calculate_dimension(),
                "freeze_panes": str(ws.freeze_panes) if ws.freeze_panes else None,
                "auto_filter_ref": ws.auto_filter.ref if ws.auto_filter and ws.auto_filter.ref else None,
                "merged_ranges": [str(rng) for rng in list(ws.merged_cells.ranges)[:30]],
                "formulas_sample": formulas,
                **summary,
            }
        )

    wb.close()
    return {
        "file": path.name,
        "engine": "openpyxl",
        "sheet_count": len(sheets_out),
        "sheets": sheets_out,
    }


def _col_letters_to_index(cell_ref: str) -> int:
    m = re.match(r"^([A-Z]+)", cell_ref.upper())
    if not m:
        return 0
    idx = 0
    for ch in m.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(idx - 1, 0)


def inspect_with_stdlib_zip(path: Path, sample_rows: int, max_scan_rows: int) -> Dict[str, Any]:
    """Pure Python stdlib .xlsx inspector for environments without openpyxl."""
    ns = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }
    with zipfile.ZipFile(path, "r") as zf:
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst_root.findall("main:si", ns):
                texts = [t.text or "" for t in si.findall(".//main:t", ns)]
                shared_strings.append("".join(texts))

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                rid = rel.attrib.get("Id", "")
                target = rel.attrib.get("Target", "").lstrip("/")
                if not target.startswith("xl/"):
                    target = f"xl/{target}"
                rels_map[rid] = target

        sheets_out: List[Dict[str, Any]] = []
        for idx, sh in enumerate(wb_root.findall(".//main:sheet", ns), start=1):
            name = sh.attrib.get("name", f"Sheet{idx}")
            state = sh.attrib.get("state", "visible")
            rid = sh.attrib.get(f"{{{ns['r']}}}id", "")
            xml_path = rels_map.get(rid, f"xl/worksheets/sheet{idx}.xml")
            if xml_path not in zf.namelist():
                continue

            ws_root = ET.fromstring(zf.read(xml_path))
            dim_el = ws_root.find("main:dimension", ns)
            dimensions = dim_el.attrib.get("ref") if dim_el is not None else None
            af_el = ws_root.find("main:autoFilter", ns)
            auto_filter = af_el.attrib.get("ref") if af_el is not None else None
            pane_el = ws_root.find(".//main:pane", ns)
            freeze_panes = pane_el.attrib.get("topLeftCell") if pane_el is not None else None
            merged = [
                mc.attrib.get("ref", "")
                for mc in ws_root.findall(".//main:mergeCell", ns)[:30]
                if mc.attrib.get("ref")
            ]

            rows_raw: List[List[Any]] = []
            formulas: List[Dict[str, str]] = []
            for r_idx, row_el in enumerate(ws_root.findall(".//main:sheetData/main:row", ns), start=1):
                if r_idx > max_scan_rows:
                    break
                row_vals: List[Any] = []
                for c_el in row_el.findall("main:c", ns):
                    ref = c_el.attrib.get("r", "")
                    col_i = _col_letters_to_index(ref) if ref else len(row_vals)
                    while len(row_vals) <= col_i:
                        row_vals.append(None)
                    ctype = c_el.attrib.get("t", "")
                    f_el = c_el.find("main:f", ns)
                    v_el = c_el.find("main:v", ns)
                    is_el = c_el.find("main:is", ns)

                    if f_el is not None and f_el.text and len(formulas) < 30:
                        formulas.append({"cell": ref, "formula": f"={f_el.text}"})

                    val: Optional[Any] = None
                    if ctype == "s" and v_el is not None and v_el.text is not None:
                        s_idx = int(v_el.text)
                        val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else v_el.text
                    elif ctype == "inlineStr" and is_el is not None:
                        val = "".join(t.text or "" for t in is_el.findall(".//main:t", ns))
                    elif v_el is not None and v_el.text is not None:
                        raw_v = v_el.text
                        try:
                            val = int(raw_v) if "." not in raw_v else float(raw_v)
                        except ValueError:
                            val = raw_v
                    elif f_el is not None and f_el.text:
                        val = f"={f_el.text}"
                    row_vals[col_i] = val
                rows_raw.append(row_vals)

            headers = [str(x) if x is not None else "" for x in rows_raw[0]] if rows_raw else []
            data_rows = rows_raw[1:] if len(rows_raw) > 1 else []
            summary = _summarize_rows(headers, data_rows, sample_rows=sample_rows)

            sheets_out.append(
                {
                    "name": name,
                    "sheet_state": state,
                    "hidden": state != "visible",
                    "dimensions": dimensions,
                    "freeze_panes": freeze_panes,
                    "auto_filter_ref": auto_filter,
                    "merged_ranges": merged,
                    "formulas_sample": formulas,
                    **summary,
                }
            )

    return {
        "file": path.name,
        "engine": "python_stdlib_xlsx_xml",
        "sheet_count": len(sheets_out),
        "sheets": sheets_out,
    }


def inspect_workbook(path: Path, sample_rows: int = 5, max_scan_rows: int = 2000, force_stdlib: bool = False) -> Dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Workbook not found: {path}")
    if not force_stdlib and _has_openpyxl():
        return inspect_with_openpyxl(path, sample_rows=sample_rows, max_scan_rows=max_scan_rows)
    return inspect_with_stdlib_zip(path, sample_rows=sample_rows, max_scan_rows=max_scan_rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect an .xlsx workbook into controlled JSON context.")
    parser.add_argument("workbook", help="Path to .xlsx file (read-only).")
    parser.add_argument("--sample-rows", type=int, default=5, help="Max sample rows per sheet (default: 5).")
    parser.add_argument("--max-scan-rows", type=int, default=2000, help="Max rows scanned per sheet (default: 2000).")
    parser.add_argument("--force-stdlib", action="store_true", help="Force pure-stdlib XML reader even if openpyxl exists.")
    args = parser.parse_args()

    try:
        report = inspect_workbook(
            Path(args.workbook),
            sample_rows=args.sample_rows,
            max_scan_rows=args.max_scan_rows,
            force_stdlib=args.force_stdlib,
        )
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
