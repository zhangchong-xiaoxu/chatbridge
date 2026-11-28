#!/usr/bin/env python3
"""Context Adapter: Read-only environment and optional-package probe.

Never assumes packages or binaries exist — checks and reports structured JSON
so a Chat-only AI can decide how to proceed based on real machine capabilities.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import platform
import shutil
import sys
from typing import Any, Dict, List

DEFAULT_PACKAGES = [
    "openpyxl",
    "pandas",
    "xlsxwriter",
    "pywin32",
    "win32com",
    "pypdf",
    "docx",
    "PIL",
    "yaml",
    "requests",
]

DEFAULT_BINARIES = [
    "python",
    "python3",
    "git",
    "node",
    "sqlite3",
    "ffmpeg",
]


def probe_environment(extra_packages: List[str]) -> Dict[str, Any]:
    pkg_names = list(dict.fromkeys(DEFAULT_PACKAGES + extra_packages))
    packages: Dict[str, bool] = {}
    for name in pkg_names:
        try:
            packages[name] = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            packages[name] = False

    binaries: Dict[str, bool] = {b: shutil.which(b) is not None for b in DEFAULT_BINARIES}
    stdlib_modules = {
        mod: importlib.util.find_spec(mod) is not None
        for mod in ("sqlite3", "csv", "zipfile", "xml.etree.ElementTree", "http.server", "unittest")
    }

    return {
        "python_version": platform.python_version(),
        "python_executable_name": sys.executable.split("\\")[-1].split("/")[-1],
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "stdlib_capabilities": stdlib_modules,
        "binaries_on_path": binaries,
        "optional_python_packages": packages,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe Python runtime, binaries, and optional packages.")
    parser.add_argument(
        "--check-package",
        action="append",
        default=[],
        help="Additional Python module name to probe (repeatable).",
    )
    args = parser.parse_args()
    report = probe_environment(args.check_package)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
