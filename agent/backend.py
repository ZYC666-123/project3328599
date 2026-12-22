# SPDX-License-Identifier: Apache-2.0
"""Scheduler backends — the only seam between the agent and sched_ext.

The agent never touches scx binaries or /sys/kernel/sched_ext directly.
See docs/interface.md for the wire contract.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import socket
import time
from typing import Protocol
from urllib.parse import urlsplit

from .models import DEFAULT_POLICY, ApplyResult, ErrorCode, PolicyInfo, Status


class BackendError(RuntimeError):
    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class SchedulerBackend(Protocol):
    def list_policies(self) -> list[PolicyInfo]: ...

    def apply(self, policy: str, params: dict) -> ApplyResult: ...

    def status(self) -> Status: ...

    def unload(self) -> None: ...


DEFAULT_POLICIES = (
    PolicyInfo("scx_simple", switch_cost_ms=500),
    PolicyInfo("scx_rusty", switch_cost_ms=300),
    PolicyInfo("scx_lavd", switch_cost_ms=400),
    PolicyInfo("scx_bpfland", switch_cost_ms=350),
    PolicyInfo("scx_ace", version="0.1", switch_cost_ms=450),
)


def _params_key(params: dict) -> str:
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class MockBackend:
    """In-process backend: simulates switch latency, idempotency and watchdog fallback."""

    def __init__(
        self,
        policies: tuple[PolicyInfo, ...] = DEFAULT_POLICIES,
        supported: bool = True,
        switch_ms: int = 0,
    ):
        self._policies = {info.name: info for info in policies}
        self._supported = supported
        self._switch_ms = switch_ms
        self._state = "disabled"
        self._ops: str | None = None
        self._key: str | None = None
        self._enabled_at: int | None = None
        self._fallback = False

    @staticmethod
    def _now_ms() -> int:
        return int(time.monotonic() * 1000)

    def list_policies(self) -> list[PolicyInfo]:
        return list(self._policies.values())

    def apply(self, policy: str, params: dict) -> ApplyResult:
        if not self._supported:
            return ApplyResult.failure(ErrorCode.NOT_SUPPORTED, "kernel has no /sys/kernel/sched_ext")
        if not isinstance(params, dict):
            return ApplyResult.failure(ErrorCode.PARAM, "params must be an object")
        if policy == DEFAULT_POLICY:
            if params:
                return ApplyResult.failure(
                    ErrorCode.PARAM, "default policy takes no params"
                )
            if self._state in ("enabling", "disabling"):
                return ApplyResult.failure(ErrorCode.BUSY, "policy service is switching")
            self._state = "disabled"
            self._ops = None
            self._key = None
            self._enabled_at = None
            # default maps to unload: preserve observed fallback until next apply.
            return ApplyResult(ok=True, ops=None, switch_ms=0, state="disabled")
        info = self._policies.get(policy)
        if info is None:
            return ApplyResult.failure(ErrorCode.PARAM, f"unknown policy: {policy}")
        key = _params_key(params)
        if self._state == "enabled" and self._ops == policy and key == self._key:
            return ApplyResult.success(policy, 0)
        if self._state in ("enabling", "disabling"):
            return ApplyResult.failure(ErrorCode.BUSY, "policy service is switching")
        delay = self._switch_ms if self._switch_ms is not None else info.switch_cost_ms
        self._state = "enabling"
        self._fallback = False
        if delay:
            time.sleep(delay / 1000)
        self._state = "enabled"
        self._ops = policy
        self._key = key
        self._enabled_at = self._now_ms()
        return ApplyResult.success(policy, delay)

    def status(self) -> Status:
        uptime = 0
        if self._state == "enabled" and self._enabled_at is not None:
            uptime = self._now_ms() - self._enabled_at
        return Status(state=self._state, ops=self._ops, uptime_ms=uptime, fallback=self._fallback)

    def unload(self) -> None:
        self._state = "disabled"
        self._ops = None
        self._key = None
        self._enabled_at = None
        # Keep observed fallback until the next successful apply (interface.md §1 rule 4).

    def inject_fallback(self) -> None:
        """Simulate the kernel watchdog kicking the scheduler out."""
        self._state = "disabled"
        self._ops = None
        self._key = None
        self._enabled_at = None
        self._fallback = True


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._unix_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self._unix_path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


class HttpBackend:
    """Talks to the teammate's policy_service over Unix socket or TCP."""

    def __init__(self, address: str, timeout: float = 5.0):
        self._address = address
        self._timeout = timeout
        if address.startswith("unix://"):
            self._unix_path = address[len("unix://") :]
            self._host = None
            self._port = None
        else:
            parts = urlsplit(address)
            if parts.scheme != "http" or not parts.hostname:
                raise ValueError(f"unsupported backend address: {address}")
            self._unix_path = None
            self._host = parts.hostname
            self._port = parts.port or 80

    def _connection(self) -> http.client.HTTPConnection:
        if self._unix_path:
            return _UnixHTTPConnection(self._unix_path, self._timeout)
        assert self._host is not None
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _request(self, method: str, path: str, payload: dict | None = None) -> object:
        body = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn = self._connection()
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            status = response.status
        except (OSError, http.client.HTTPException) as exc:
            raise BackendError(
                ErrorCode.UNKNOWN, f"policy_service request failed: {exc}"
            ) from exc
        finally:
            conn.close()
        if status != 200:
            raise BackendError(ErrorCode.UNKNOWN, f"HTTP {status}: {raw[:200]!r}")
        try:
            return json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BackendError(ErrorCode.UNKNOWN, "invalid JSON from policy_service") from exc

    @staticmethod
    def _as_dict(data: object) -> dict:
        if not isinstance(data, dict):
            raise BackendError(ErrorCode.UNKNOWN, "policy_service returned non-object JSON")
        return data

    def list_policies(self) -> list[PolicyInfo]:
        data = self._request("GET", "/policies")
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("policies", [])
        else:
            items = []
        try:
            return [
                PolicyInfo(
                    name=str(item["name"]),
                    version=str(item.get("version", "1.0")),
                    switch_cost_ms=int(item.get("switch_cost_ms", 0)),
                    params_schema=dict(item.get("params_schema") or {}),
                )
                for item in items
            ]
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise BackendError(
                ErrorCode.UNKNOWN, f"malformed /policies response: {exc}"
            ) from exc

    def apply(self, policy: str, params: dict) -> ApplyResult:
        if policy == DEFAULT_POLICY:
            if not isinstance(params, dict) or params:
                return ApplyResult.failure(
                    ErrorCode.PARAM, "default policy takes no params"
                )
            data = self._as_dict(self._request("POST", "/unload", {}))
            if data.get("ok") is not True:
                error = data.get("error")
                if error is None:
                    error = {}
                elif not isinstance(error, dict):
                    raise BackendError(
                        ErrorCode.UNKNOWN,
                        "malformed /unload response: error must be an object",
                    )
                return ApplyResult(
                    ok=False,
                    error={
                        "code": str(error.get("code", ErrorCode.UNKNOWN.value)),
                        "message": str(error.get("message", "unload failed")),
                    },
                )
            return ApplyResult(ok=True, ops=None, switch_ms=0, state="disabled")
        data = self._as_dict(
            self._request("POST", "/apply", {"policy": policy, "params": params})
        )
        ok = data.get("ok")
        if not isinstance(ok, bool):
            raise BackendError(
                ErrorCode.UNKNOWN, "malformed /apply response: ok must be a boolean"
            )
        if ok:
            switch_ms = data.get("switch_ms")
            if switch_ms is not None and (
                isinstance(switch_ms, bool) or not isinstance(switch_ms, int)
            ):
                raise BackendError(
                    ErrorCode.UNKNOWN,
                    f"malformed /apply response: switch_ms={switch_ms!r}",
                )
            return ApplyResult(
                ok=True,
                ops=data.get("ops", policy),
                switch_ms=switch_ms,
                state=data.get("state", "enabled"),
            )
        error = data.get("error")
        if error is None:
            error = {}
        elif not isinstance(error, dict):
            raise BackendError(
                ErrorCode.UNKNOWN, "malformed /apply response: error must be an object"
            )
        return ApplyResult(
            ok=False,
            error={
                "code": str(error.get("code", ErrorCode.UNKNOWN.value)),
                "message": str(error.get("message", "apply failed")),
            },
        )

    def status(self) -> Status:
        data = self._as_dict(self._request("GET", "/status"))
        try:
            return Status.from_dict(data)
        except (TypeError, ValueError) as exc:
            raise BackendError(
                ErrorCode.UNKNOWN, f"malformed /status response: {exc}"
            ) from exc

    def unload(self) -> None:
        data = self._as_dict(self._request("POST", "/unload", {}))
        if data.get("ok") is not True:
            error = data.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            raise BackendError(
                ErrorCode.UNKNOWN,
                str(message or "unload failed"),
            )


def backend_from_spec(spec: str, timeout: float = 5.0) -> SchedulerBackend:
    """Build a backend from a CLI/profile spec: 'mock' or an HTTP/Unix address."""
    if spec == "mock":
        return MockBackend()
    return HttpBackend(spec, timeout=timeout)
