# SPDX-License-Identifier: Apache-2.0
"""HttpBackend must turn transport faults and malformed payloads into BackendError.

The loop only guards backend calls against BackendError, so any other exception
leaks out of the main loop and kills the agent.
"""

from __future__ import annotations

import os
import socketserver
import tempfile
import threading
import unittest

from agent.backend import BackendError, HttpBackend


class _PayloadHandler(socketserver.BaseRequestHandler):
    payload = b""

    def handle(self) -> None:
        try:
            self.request.recv(65536)
            self.request.sendall(self.payload)
        except OSError:
            pass


class OneShotPayloadServer:
    def __init__(self, payload: bytes):
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "policy.sock")
        handler = type("Handler", (_PayloadHandler,), {"payload": payload})
        self._server = socketserver.UnixStreamServer(self.path, handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "OneShotPayloadServer":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
        self._dir.cleanup()

    def backend(self) -> HttpBackend:
        return HttpBackend(f"unix://{self.path}", timeout=1.0)


def _http(body: bytes) -> bytes:
    return (
        b"HTTP/1.1 200 OK\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\n\r\n"
        + body
    )


class TestHttpBackendRobustness(unittest.TestCase):
    def _assert_backend_error(self, payload: bytes, operation: str) -> None:
        with OneShotPayloadServer(payload) as server:
            backend = server.backend()
            with self.assertRaises(BackendError):
                if operation == "status":
                    backend.status()
                elif operation == "policies":
                    backend.list_policies()
                elif operation == "apply":
                    backend.apply("scx_rusty", {})
                elif operation == "unload":
                    backend.unload()
                else:
                    self.fail(f"unknown operation: {operation}")

    def test_bad_status_line(self) -> None:
        self._assert_backend_error(b"GARBAGE\r\n\r\n", "status")

    def test_incomplete_body(self) -> None:
        payload = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{"
        self._assert_backend_error(payload, "status")

    def test_invalid_json_body(self) -> None:
        self._assert_backend_error(_http(b"not-json"), "status")

    def test_status_payload_has_wrong_type(self) -> None:
        self._assert_backend_error(
            _http(b'{"state":"enabled","uptime_ms":"oops"}'), "status"
        )

    def test_policies_item_missing_name(self) -> None:
        self._assert_backend_error(_http(b'[{"version":"1.0"}]'), "policies")

    def test_apply_ok_is_not_boolean(self) -> None:
        self._assert_backend_error(_http(b'{"ok":"yes"}'), "apply")

    def test_apply_error_is_not_object(self) -> None:
        self._assert_backend_error(_http(b'{"ok":false,"error":"boom"}'), "apply")

    def test_apply_switch_ms_is_not_integer(self) -> None:
        self._assert_backend_error(
            _http(b'{"ok":true,"ops":"scx_rusty","switch_ms":"fast"}'), "apply"
        )

    def test_unload_error_is_not_object(self) -> None:
        self._assert_backend_error(_http(b'{"ok":false,"error":"boom"}'), "unload")


if __name__ == "__main__":
    unittest.main()
