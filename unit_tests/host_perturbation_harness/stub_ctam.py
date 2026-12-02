#!/usr/bin/env python3
"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: Runs one CTAM test against a fake Redfish task server (and the stubs in internal_interfaces),
              for the host perturbation scenarios.

Usage: CTAM_DIR=... stub_ctam.py SCENARIO_DIR TEST_ID

SCENARIO_DIR/task.json drives the fake staging task:
  complete_after: the task completes on this GET
  fail_at: the task ends in Exception/Critical on this GET
  fail_messages: Messages of the failed task
  error_polls: GETs answered with HTTP 500 and a non-JSON body
"""

import json
import os
import runpy
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCENARIO_DIR = os.path.abspath(sys.argv[1])
TEST_ID = sys.argv[2]
CTAM_DIR = os.environ["CTAM_DIR"]
HARNESS = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(SCENARIO_DIR, "task.json")) as f:
    TASK = json.load(f)
_polls = [0]
_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, content_type="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.rstrip("/") == "/redfish/v1":
            return self._send(200, {"@odata.id": "/redfish/v1", "RedfishVersion": "1.15.0"})
        if self.path == "/redfish/v1/TaskService/Tasks/1":
            with _lock:
                _polls[0] += 1
                n = _polls[0]
            if n in TASK.get("error_polls", []):
                return self._send(500, "internal error", "text/plain")
            if TASK.get("fail_at") and n >= TASK["fail_at"]:
                return self._send(
                    200,
                    {
                        "Id": "1",
                        "TaskState": "Exception",
                        "TaskStatus": "Critical",
                        "PercentComplete": 40,
                        "Messages": TASK.get("fail_messages", []),
                    },
                )
            total = TASK.get("complete_after", 10)
            if n >= total:
                return self._send(
                    200, {"Id": "1", "TaskState": "Completed", "TaskStatus": "OK", "PercentComplete": 100}
                )
            return self._send(
                200, {"Id": "1", "TaskState": "Running", "TaskStatus": "OK", "PercentComplete": int(100 * n / total)}
            )
        return self._send(404, {"error": {"code": "Base.1.0.ResourceMissingAtURI", "message": self.path}})


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()

workspace = os.path.join(SCENARIO_DIR, "workspace")
dut_path = os.path.join(workspace, "dut_info.json")
with open(dut_path) as f:
    dut = json.load(f)
dut["properties"]["ConnectionPort"]["value"] = str(server.server_address[1])
with open(dut_path, "w") as f:
    json.dump(dut, f, indent=2)

# Polls and host waits sleep for real elsewhere; keep the scenario short.
_real_sleep = time.sleep
time.sleep = lambda seconds: _real_sleep(min(seconds, 0.05))
sys.path.insert(0, CTAM_DIR)
import utils.host_perturbation  # noqa: E402

utils.host_perturbation._FAILED_REBOOT_WATCH_SECONDS = 3
utils.host_perturbation._MIN_REBOOT_WATCH_SECONDS = 1

os.environ["HOST_PERTURBATION_HARNESS_DIR"] = SCENARIO_DIR
sys.path.insert(0, HARNESS)  # internal_interfaces stubs
os.chdir(SCENARIO_DIR)
sys.argv = [os.path.join(CTAM_DIR, "ctam.py"), "-w", workspace, "-t", TEST_ID]
runpy.run_path(sys.argv[0], run_name="__main__")
