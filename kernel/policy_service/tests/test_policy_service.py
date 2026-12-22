# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations
import http.client, json, socket, sys, tempfile, threading, time, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from server import PolicyBackend, RequestHandler, ThreadingUnixHTTPServer

class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self,path):
        super().__init__("localhost")
        self.path=path
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.connect(self.path)

class PolicyBackendTests(unittest.TestCase):
    def test_policy_metadata(self):
        items=PolicyBackend(switch_ms=0).policies()
        self.assertEqual([x["name"] for x in items],["scx_simple","scx_rusty","scx_lavd","scx_bpfland","scx_ace"])
        self.assertEqual(items[-1]["version"],"0.1")
    def test_apply_idempotency(self):
        b=PolicyBackend(switch_ms=0)
        self.assertTrue(b.apply("scx_rusty",{"slice_us":1000})["ok"])
        self.assertEqual(b.apply("scx_rusty",{"slice_us":1000}),{"ok":True,"switch_ms":0,"state":"enabled"})
    def test_parameter_and_unsupported_errors(self):
        self.assertEqual(PolicyBackend(switch_ms=0).apply("scx_nope",{})["error"]["code"],"E_PARAM")
        self.assertEqual(PolicyBackend(switch_ms=0,supported=False).apply("scx_simple",{})["error"]["code"],"E_NOT_SUPPORTED")
    def test_busy_during_async_transition(self):
        b=PolicyBackend(switch_ms=180); result={}
        worker=threading.Thread(target=lambda:result.update(b.apply("scx_rusty",{})))
        worker.start()
        deadline=time.monotonic()+1
        while b.status()["state"]!="enabling" and time.monotonic()<deadline:
            time.sleep(0.005)
        self.assertEqual(b.status()["state"],"enabling")
        self.assertEqual(b.apply("scx_lavd",{})["error"]["code"],"E_BUSY")
        worker.join(timeout=2)
        self.assertTrue(result.get("ok"))
    def test_failed_apply_rolls_back(self):
        b=PolicyBackend(switch_ms=0,fail_policies={"scx_lavd"})
        self.assertTrue(b.apply("scx_rusty",{})["ok"])
        self.assertEqual(b.apply("scx_lavd",{})["error"]["code"],"E_LOAD_FAIL")
        self.assertEqual(b.status()["ops"],"scx_rusty")
        self.assertEqual(b.status()["state"],"enabled")
    def test_fallback_lifecycle(self):
        b=PolicyBackend(switch_ms=0,fail_policies={"scx_rusty"},fallback_on_start=True)
        self.assertTrue(b.status()["fallback"])
        self.assertTrue(b.apply("scx_simple",{})["ok"])
        self.assertFalse(b.status()["fallback"])
        b.inject_fallback()
        self.assertTrue(b.status()["fallback"])
        for _ in range(2):
            self.assertEqual(b.unload(), {"ok":True,"state":"disabled"})
            self.assertTrue(b.status()["fallback"])
        self.assertEqual(b.apply("scx_rusty",{})["error"]["code"], "E_LOAD_FAIL")
        self.assertTrue(b.status()["fallback"])
        self.assertTrue(b.apply("scx_simple",{})["ok"])
        self.assertFalse(b.status()["fallback"])

class HttpContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=str(Path(self.tmp.name)/"policy.sock")
        self.server=ThreadingUnixHTTPServer(self.path,RequestHandler)
        self.server.backend=PolicyBackend(switch_ms=0)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
    def tearDown(self):
        self.server.shutdown(); self.server.server_close()
        self.thread.join(timeout=2); self.tmp.cleanup()
    def request(self,method,path,payload=None):
        conn=UnixHTTPConnection(self.path)
        body=None if payload is None else json.dumps(payload)
        headers={"Content-Type":"application/json"} if body is not None else {}
        conn.request(method,path,body=body,headers=headers)
        response=conn.getresponse()
        data=json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status,data
    def test_four_endpoints(self):
        status,policies=self.request("GET","/policies")
        self.assertEqual(status,200); self.assertEqual(len(policies),5)
        status,applied=self.request("POST","/apply",{"policy":"scx_rusty","params":{}})
        self.assertEqual(status,200); self.assertTrue(applied["ok"])
        status,current=self.request("GET","/status")
        self.assertEqual(status,200); self.assertEqual(current["ops"],"scx_rusty")
        self.assertIn("uptime_ms",current)
        status,unloaded=self.request("POST","/unload",{})
        self.assertEqual(status,200); self.assertEqual(unloaded,{"ok":True,"state":"disabled"})
    def test_malformed_json(self):
        conn=UnixHTTPConnection(self.path)
        conn.request("POST","/apply",body="{bad",headers={"Content-Type":"application/json"})
        response=conn.getresponse()
        data=json.loads(response.read().decode("utf-8")); conn.close()
        self.assertEqual(response.status,200)
        self.assertEqual(data["error"]["code"],"E_PARAM")

if __name__=="__main__":
    unittest.main(verbosity=2)
