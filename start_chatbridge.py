#!/usr/bin/env python3
"""Stable localhost launcher for ChatBridge Browser UI.

Usage:
  python start_chatbridge.py [--workspace PATH] [--port 8765] [--no-browser]
"""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

from web_ui import create_server


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Launch ChatBridge Local Approval Console on http://127.0.0.1:8765"
    )
    parser.add_argument(
        "--workspace",
        default=".",
        help="Target project workspace directory (default: current directory).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Localhost port to bind (default: 8765; pass 0 for an ephemeral free port).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the default web browser.",
    )
    args = parser.parse_args()

    workspace_path = Path(args.workspace).resolve()
    if not workspace_path.is_dir():
        print(f"Error: workspace directory does not exist: {workspace_path}", file=sys.stderr)
        return 1

    server = create_server(workspace=workspace_path, host="127.0.0.1", port=args.port)
    host, port = server.server_address[:2]
    url = f"http://{host}:{port}"

    print("=" * 60)
    print("ChatBridge Local Approval Console")
    print(f"  URL       : {url} (localhost-only)")
    print(f"  Workspace : {workspace_path}")
    print("  Press Ctrl+C to stop.")
    print("=" * 60)

    if not args.no_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping ChatBridge...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
