#!/usr/bin/env python3
"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: Fake host OS for the host perturbation scenarios.

Usage (as HostCommandPrefix, or behind fake_ssh_server): fake_host.py STATE_DIR COMMAND

STATE_DIR/state.json configures the host:
  rules: {substring: rc}   commands containing substring exit with rc (checked first)
  downtime: seconds the host stays down after "systemctl reboot"
  shutdown_delay: seconds between the reboot command and the host going down
  always_down: the host never answers
Every command is appended to STATE_DIR/commands.log.
"""

import json
import os
import sys
import time

state_dir, command = sys.argv[1], sys.argv[2]
state_path = os.path.join(state_dir, "state.json")
with open(state_path) as f:
    state = json.load(f)
now = time.time()


def finish(rc, note=""):
    with open(os.path.join(state_dir, "commands.log"), "a") as f:
        f.write(json.dumps({"t": now, "command": command, "rc": rc, "note": note}) + "\n")
    if rc:
        sys.stderr.write(f"fake host: {note or 'failed'}\n")
    sys.exit(rc)


down_from, down_until = state.get("down_from"), state.get("down_until")
if state.get("always_down") or (down_from is not None and down_from <= now < down_until):
    finish(255, "ssh: connect to host fakehost port 22: Connection refused")
for substring, rc in state.get("rules", {}).items():
    if substring in command:
        finish(rc, f"rule {substring!r}")
if command in ("systemctl reboot", "reboot"):
    state["down_from"] = now + state.get("shutdown_delay", 0.5)
    state["down_until"] = state["down_from"] + state.get("downtime", 2)
    state["reboots"] = state.get("reboots", 0) + 1
    with open(state_path, "w") as f:
        json.dump(state, f)
    finish(0, "rebooting")
finish(0)
