"""HTTP server exposing the Alcovia assistant tools, schema discovery, and reset endpoint."""

from __future__ import annotations

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.auth import authenticate
from app.errors import ToolError
from app.schemas import TOOLS_SCHEMA
from app.store import DataStore
from app.tools import TOOL_REGISTRY

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def make_handler(store: DataStore, quiet: bool = False) -> type[BaseHTTPRequestHandler]:
    """Bind a DataStore instance to a BaseHTTPRequestHandler subclass."""

    class ToolRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            if not quiet:
                super().log_message(format, *args)

        def _send_json(self, status_code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length_header = self.headers.get("Content-Length")
            if length_header is None:
                return {}
            try:
                content_length = int(length_header)
            except ValueError as exc:
                raise ToolError("invalid_request", "Invalid Content-Length header.") from exc
            if content_length <= 0:
                return {}
            raw = self.rfile.read(content_length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ToolError("invalid_request", f"Invalid JSON request body: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ToolError("invalid_request", "Request body must be a JSON object.")
            return parsed

        def do_GET(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/tools":
                self._send_json(200, {"tools": TOOLS_SCHEMA})
                return
            if path == "/health":
                self._send_json(200, {"ok": True, "now": store.now.isoformat()})
                return
            self._send_json(
                404,
                {"ok": False, "error": {"code": "not_found", "message": f"Unknown endpoint: GET {path}"}},
            )

        def do_POST(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/reset":
                store.reset()
                self._send_json(200, {"ok": True, "data": {"reset": True}})
                return

            if path.startswith("/tools/"):
                tool_name = path[len("/tools/"):]
                tool_fn = TOOL_REGISTRY.get(tool_name)
                if tool_fn is None:
                    self._send_json(
                        404,
                        {
                            "ok": False,
                            "error": {"code": "not_found", "message": f"Unknown tool '{tool_name}'."},
                        },
                    )
                    return

                try:
                    body = self._read_json_body()
                except ToolError as exc:
                    self._send_json(400, {"ok": False, "error": exc.to_dict()})
                    return

                try:
                    extra_top = sorted(set(body.keys()) - {"caller_id", "role", "args"})
                    if extra_top:
                        raise ToolError(
                            "invalid_request",
                            f"Unexpected request field(s): {', '.join(extra_top)}.",
                        )
                    caller = authenticate(store, body.get("caller_id"), body.get("role"))
                    data = tool_fn(store, caller, body.get("args"))
                    self._send_json(200, {"ok": True, "data": data})
                except ToolError as exc:
                    self._send_json(200, {"ok": False, "error": exc.to_dict()})
                return

            self._send_json(
                404,
                {"ok": False, "error": {"code": "not_found", "message": f"Unknown endpoint: POST {path}"}},
            )

    return ToolRequestHandler


def create_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    data_dir: Path | None = None,
    actions_log_path: Path | None = None,
    quiet: bool = False,
) -> tuple[ThreadingHTTPServer, DataStore]:
    """Instantiate the DataStore and ThreadingHTTPServer."""
    store = DataStore(
        data_dir=data_dir or (DEFAULT_ROOT / "data"),
        actions_log_path=actions_log_path or (DEFAULT_ROOT / "actions_log.jsonl"),
    )
    server = ThreadingHTTPServer((host, port), make_handler(store, quiet=quiet))
    return server, store


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Alcovia assistant tool HTTP service.")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args()

    server, _ = create_server(host=args.host, port=args.port)
    print(f"Alcovia tool service listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
