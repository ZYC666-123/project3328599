# SPDX-License-Identifier: Apache-2.0
"""A throwaway policy_service used by the HTTP contract tests.

It implements the same wire protocol as the real service, backed by MockBackend.
"""

from __future__ import annotations

import dataclasses
import json
import os
import socketserver
import tempfile
import threading
from http.server import BaseHTTPRequestHandler

from agent.backend import MockBackend


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    backend: MockBackend

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _not_found(self) -> None:
        self._send({"ok": False, "error": {"code": "E_UNKNOWN", "message": "not found"}}, 404)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/policies":
            self._send([policy.to_dict() for policy in self.backend.list_policies()])
        elif self.path == "/status":
            self._send(dataclasses.asdict(self.backend.status()))
        else:
            self._not_found()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}
        if self.path == "/apply":
            policy = str(body.get("policy"))
            if policy == "default":
                self._send(
                    {
                        "ok": False,
                        "error": {
                            "code": "E_PARAM",
                            "message": "unknown policy: default",
                        },
                    }
                )
                return
            result = self.backend.apply(policy, body.get("params") or {})
            self._send(dataclasses.asdict(result))
        elif self.path == "/unload":
            self.backend.unload()
            self._send({"ok": True, "state": "disabled"})
        else:
            self._not_found()


class _ThreadingUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class FakePolicyService:
    def __init__(self, switch_ms: int = 0) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "policy.sock")
        self.backend = MockBackend(switch_ms=switch_ms)
        handler = type("Handler", (_Handler,), {"backend": self.backend})
        self._server = _ThreadingUnixServer(self.path, handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
        self._dir.cleanup()
