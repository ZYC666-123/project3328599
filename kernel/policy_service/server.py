#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""ACE policy_service: D2 Mock by default, opt-in real D7 sched_ext backend."""
from __future__ import annotations
import argparse, copy, hashlib, json, logging, os, signal, socket, socketserver, stat, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from scx_backend import ScxBackend, ace_schema, _normalize_params

POLICIES = (
    {"name":"scx_simple","version":"1.0","switch_cost_ms":500,"params_schema":{}},
    {"name":"scx_rusty","version":"1.0","switch_cost_ms":300,"params_schema":{}},
    {"name":"scx_lavd","version":"1.0","switch_cost_ms":400,"params_schema":{}},
    {"name":"scx_bpfland","version":"1.0","switch_cost_ms":350,"params_schema":{}},
    {"name":"scx_ace","version":"0.1","switch_cost_ms":450,"params_schema":ace_schema()},
)
POLICY_NAMES = {p["name"] for p in POLICIES}
MAX_BODY_BYTES, MAX_SWITCH_MS = 1024 * 1024, 3000

def error(code: str, message: str) -> dict:
    return {"ok":False,"error":{"code":code,"message":message}}

class PolicyBackend:
    """Thread-safe in-memory mock; it never touches real SCX/kernel state."""
    def __init__(self, switch_ms=300, supported=True, fail_policies=None, fallback_on_start=False):
        if switch_ms < 0:
            raise ValueError("switch_ms must be >= 0")
        self._lock = threading.RLock()
        self._switch_ms = switch_ms
        self._supported = supported
        self._fail_policies = set(fail_policies or ())
        self._state, self._ops = "disabled", None
        self._params, self._params_key = {}, None
        self._enabled_at = None
        self._fallback = fallback_on_start

    def policies(self):
        return copy.deepcopy(list(POLICIES))

    def status(self):
        with self._lock:
            uptime = 0
            if self._state == "enabled" and self._enabled_at is not None:
                uptime = max(0, int((time.monotonic() - self._enabled_at) * 1000))
            return {"state":self._state,"ops":self._ops,"uptime_ms":uptime,"fallback":self._fallback}

    def apply(self, policy, params=None):
        if not isinstance(policy, str) or policy not in POLICY_NAMES:
            return error("E_PARAM", f"unknown or invalid policy: {policy!r}")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return error("E_PARAM", "params must be a JSON object")
        try:
            if policy == "scx_ace":
                params = _normalize_params(policy, params)
            canonical = json.dumps(params, sort_keys=True, separators=(",",":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            return error("E_PARAM", str(exc))
        key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        with self._lock:
            if not self._supported:
                return error("E_NOT_SUPPORTED", "kernel has no sched_ext or BTF support")
            if self._state in ("enabling","disabling"):
                return error("E_BUSY", "policy service is switching")
            if self._state == "enabled" and self._ops == policy and self._params_key == key:
                return {"ok":True,"switch_ms":0,"state":"enabled"}
            delay = self._switch_ms
            if delay > MAX_SWITCH_MS:
                return error("E_BUSY", "apply would exceed the 3 s blocking limit")
            previous = (self._state,self._ops,copy.deepcopy(self._params),self._params_key,self._enabled_at,self._fallback)
            self._state = "enabling"
        try:
            if delay:
                time.sleep(delay / 1000.0)
            if policy in self._fail_policies:
                raise RuntimeError("simulated sched_ext attach failure")
        except Exception as exc:
            with self._lock:
                self._state,self._ops,self._params,self._params_key,self._enabled_at,self._fallback = previous
            logging.getLogger("ace.policy_service").exception("apply failed; rolled back")
            return error("E_LOAD_FAIL", f"sched_ext attach failed: {exc}")
        with self._lock:
            self._state, self._ops = "enabled", policy
            self._params, self._params_key = copy.deepcopy(params), key
            self._enabled_at = time.monotonic()
            self._fallback = False
        return {"ok":True,"ops":policy,"switch_ms":delay,"state":"enabled"}

    def unload(self):
        with self._lock:
            if self._state in ("enabling","disabling"):
                return error("E_BUSY", "policy service is switching")
            if self._state == "disabled":
                return {"ok":True,"state":"disabled"}
            delay = self._switch_ms
            if delay > MAX_SWITCH_MS:
                return error("E_BUSY", "unload would exceed the 3 s blocking limit")
            self._state = "disabling"
        if delay:
            time.sleep(delay / 1000.0)
        with self._lock:
            self._state,self._ops = "disabled",None
            self._params,self._params_key,self._enabled_at = {},None,None
        return {"ok":True,"state":"disabled"}

    def inject_fallback(self):
        """Test hook simulating the kernel watchdog kicking sched_ext out."""
        with self._lock:
            self._state,self._ops = "disabled",None
            self._params,self._params_key,self._enabled_at = {},None,None
            self._fallback = True

class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ACE-policy_service/0.1"
    sys_version = ""
    @property
    def backend(self):
        return self.server.backend
    def log_message(self, fmt, *args):
        logging.getLogger("ace.policy_service.http").info(fmt, *args)
    def _send_json(self, payload):
        body = json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Connection","close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True
    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length","0"))
        except ValueError:
            return None,error("E_PARAM","invalid Content-Length")
        if length < 0 or length > MAX_BODY_BYTES:
            return None,error("E_PARAM","request body size is invalid")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError,json.JSONDecodeError):
            return None,error("E_PARAM","request body must be valid UTF-8 JSON")
        if not isinstance(body,dict):
            return None,error("E_PARAM","request body must be a JSON object")
        return body,None
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/policies":
            self._send_json(self.backend.policies())
        elif path == "/status":
            self._send_json(self.backend.status())
        else:
            self._send_json(error("E_UNKNOWN",f"unknown endpoint: {path}"))
    def do_POST(self):
        body, parse_error = self._read_json()
        if parse_error:
            self._send_json(parse_error)
            return
        path = urlsplit(self.path).path
        if path == "/apply":
            self._send_json(self.backend.apply(body.get("policy"),body.get("params",{})))
        elif path == "/unload":
            self._send_json(self.backend.unload())
        else:
            self._send_json(error("E_UNKNOWN",f"unknown endpoint: {path}"))

class ThreadingUnixHTTPServer(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True
class ThreadingTCPHTTPServer(socketserver.ThreadingMixIn,HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def prepare_socket(path):
    p = Path(path)
    p.parent.mkdir(parents=True,exist_ok=True)
    if not p.exists():
        return
    if not stat.S_ISSOCK(p.stat().st_mode):
        raise RuntimeError(f"refusing to remove non-socket path: {path}")
    probe = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    try:
        probe.settimeout(0.2)
        probe.connect(path)
    except OSError:
        p.unlink(missing_ok=True)
    else:
        raise RuntimeError(f"another policy_service is already listening on {path}")
    finally:
        probe.close()

def configure_logging(path):
    logger = logging.getLogger("ace.policy_service")
    logger.setLevel(logging.INFO)
    try:
        Path(path).parent.mkdir(parents=True,exist_ok=True)
        handler = logging.FileHandler(path,encoding="utf-8")
    except OSError as exc:
        handler = logging.StreamHandler(sys.stderr)
        print(f"WARNING: cannot write log {path!r}: {exc}; using stderr",file=sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)

def main(argv=None):
    parser = argparse.ArgumentParser(description="ACE policy_service (D2 Mock / D7 real sched_ext)")
    parser.add_argument("--transport",choices=("unix","tcp"),default="unix")
    parser.add_argument("--backend",choices=("mock","scx"),default="mock",help="mock (safe default) or real sched_ext backend")
    parser.add_argument("--enable-real-scx",action="store_true",help="required explicit opt-in for privileged scheduler operations")
    parser.add_argument("--scx-bin-dir",default="/usr/bin")
    parser.add_argument("--scx-sysfs-root",default="/sys/kernel/sched_ext")
    parser.add_argument("--scx-btf-path",default="/sys/kernel/btf/vmlinux")
    parser.add_argument("--scx-log-dir",default="/var/log/ace/scx")
    parser.add_argument("--scx-startup-timeout",type=float,default=2.0)
    parser.add_argument("--scx-stop-timeout", type=float, default=None,
                        help="Override stop budget (default 0.5s, standalone LAVD unload 2s)")
    parser.add_argument("--expected-kernel",default="6.12.119")
    parser.add_argument("--allow-other-kernels",action="store_true",help="disable the 6.12.119 guard for a deliberate compatibility test")
    parser.add_argument("--socket",default=os.environ.get("ACE_POLICY_SOCK","/run/ace/policy.sock"))
    parser.add_argument("--host",default="127.0.0.1")
    parser.add_argument("--port",type=int,default=8718)
    parser.add_argument("--switch-ms",type=int,default=300)
    parser.add_argument("--fail-policy",action="append",default=[])
    parser.add_argument("--unsupported",action="store_true")
    parser.add_argument("--fallback-on-start",action="store_true")
    parser.add_argument("--log-file",default=os.environ.get("ACE_POLICY_LOG","/var/log/ace/policy_service.log"))
    args = parser.parse_args(argv)
    configure_logging(args.log_file)
    if args.backend == "scx":
        if not args.enable_real_scx:
            parser.error("--backend scx requires explicit --enable-real-scx")
        if args.unsupported or args.fail_policy or args.fallback_on_start:
            parser.error("mock fault-injection flags cannot be combined with --backend scx")
        try:
            backend = ScxBackend(
                bin_dir=args.scx_bin_dir,
                sysfs_root=args.scx_sysfs_root,
                btf_path=args.scx_btf_path,
                expected_kernel=None if args.allow_other_kernels else args.expected_kernel,
                log_dir=args.scx_log_dir,
                startup_timeout=args.scx_startup_timeout,
                stop_timeout=args.scx_stop_timeout,
            )
        except (PermissionError, ValueError) as exc:
            parser.error(str(exc))
    else:
        if args.enable_real_scx or args.allow_other_kernels:
            parser.error("--enable-real-scx/--allow-other-kernels require --backend scx")
        backend = PolicyBackend(args.switch_ms,not args.unsupported,set(args.fail_policy),args.fallback_on_start)
    if args.transport == "unix":
        prepare_socket(args.socket)
        server = ThreadingUnixHTTPServer(args.socket,RequestHandler)
        address = f"unix://{args.socket}"
    else:
        server = ThreadingTCPHTTPServer((args.host,args.port),RequestHandler)
        address = f"http://{args.host}:{args.port}"
    server.backend = backend
    logging.getLogger("ace.policy_service").info("listening on %s",address)
    print(f"policy_service ({args.backend}) listening on {address}",flush=True)
    def _stop_on_sigterm(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _stop_on_sigterm)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nstopping policy_service",flush=True)
    finally:
        close = getattr(backend, "close", None)
        if callable(close):
            close()
        server.server_close()
        if args.transport == "unix":
            Path(args.socket).unlink(missing_ok=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
