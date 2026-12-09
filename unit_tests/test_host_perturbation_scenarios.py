"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: End-to-end scenarios of the host perturbation tests (F91-F94): each scenario runs the real
              ctam.py, test discovery, test runner, logging, ctam_monitor_task, HostPerturbationTest and
              HostConnection against a fake Redfish task server and a fake host, reached through
              HostCommandPrefix or through the built-in SSH client. Only the steps that need a real device are
              stubbed (host_perturbation_harness/internal_interfaces).
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

import pytest

from fake_ssh_server import FakeSSHServer

UNIT_TESTS = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.join(UNIT_TESTS, "host_perturbation_harness")
REPO = os.path.dirname(UNIT_TESTS)
CTAM_DIR = os.path.join(REPO, "ctam")
TEMPLATES = os.path.join(REPO, "json_spec", "input", "spec_1.2", "workspace")
SSH_ADDRESS = "127.0.0.2"
# paramiko's own error logging, which must not reach the console.
PARAMIKO_NOISE = ("Exception (client)", "paramiko.ssh_exception")

LOAD = {"HostInbandLoadCommand": "for i in $(seq 20); do nvidia-smi -q > /dev/null; done"}
RESET = {"HostDeviceResetCommand": "nvidia-smi -r"}
RELOAD = {"HostDriverReloadCommand": "modprobe -r nvidia && modprobe nvidia"}
REBOOT = {"HostRebootCommand": "systemctl reboot"}


def scenario(test_id, host_settings, want_result, want_reason="", host=None, task=None, stubs=None, ssh=False):
    """
    :param ssh: Reach the host through the built-in SSH client: True, or options: rekey_when_down (see
                FakeSSHServer), known_hosts (put the host's key in known_hosts), netrc_default_only (the host's
                credentials only in the .netrc default entry)
    """
    return dict(
        test_id=test_id,
        host_settings=host_settings,
        host=host or {},
        task=task or {"complete_after": 10},
        stubs=stubs or {},
        ssh=ssh,
        want_result=want_result,
        want_reason=want_reason,
    )


SCENARIOS = {
    # One passing scenario per test.
    "f91_inband_load": scenario("F91", LOAD, "PASS", task={"complete_after": 20}),
    "f92_device_reset": scenario("F92", RESET, "PASS"),
    "f93_driver_reload": scenario("F93", RELOAD, "PASS"),
    "f94_host_reboot": scenario("F94", REBOOT, "PASS", host={"downtime": 2}, task={"complete_after": 80}),
    # The perturbation does not take effect: no masking by other perturbations any more.
    "f92_reset_refused": scenario(
        "F92",
        RESET,
        "FAIL",
        "DeviceReset did not take effect while staging was in progress: rc=1, stderr: fake host: rule 'nvidia-smi -r'",
        host={"rules": {"nvidia-smi -r": 1}},
    ),
    "f91_load_never_succeeds": scenario(
        "F91", LOAD, "FAIL", "InbandLoad did not take effect", host={"rules": {"nvidia-smi": 9}}
    ),
    "f94_host_lost": scenario(
        "F94",
        dict(REBOOT, HostBootWaitTime=3),
        "FAIL",
        "Host OS did not come back within 3 s: rc=255, stderr: fake host: ssh: connect to host fakehost port 22",
        host={"downtime": 10**6},
        task={"complete_after": 30},
    ),
    "f94_reboot_command_fails": scenario(
        "F94",
        dict(HostRebootCommand="reboot-now", HostCommandTimeout=600),
        "FAIL",
        "HostReboot did not take effect while staging was in progress: host did not go down (rc=127",
        host={"rules": {"reboot-now": 127}},
    ),
    # Timing of the perturbation.
    "f92_start_percent": scenario("F92", dict(RESET, HostPerturbationStartPercent=50), "PASS"),
    "f92_start_percent_never_reached": scenario(
        "F92",
        dict(RESET, HostPerturbationStartPercent=100),
        "FAIL",
        "Staging finished before DeviceReset started (HostPerturbationStartPercent 100)",
    ),
    # Staging and the Redfish task.
    "transient_redfish_errors": scenario("F92", RESET, "PASS", task={"complete_after": 20, "error_polls": [3, 4, 5]}),
    "staging_fails": scenario(
        "F92",
        RESET,
        "FAIL",
        "FW Update Staging failed during DeviceReset: TaskState=Exception, TaskStatus=Critical",
        task={"complete_after": 80, "fail_at": 6},
    ),
    "staging_fails_only_on_excluded_targets": scenario(
        "F92",
        RESET,
        "PASS",
        task={
            "complete_after": 80,
            "fail_at": 6,
            "fail_messages": [{"Message": "Update of FW_CPLD_0 failed."}],
        },
    ),
    "redfish_gone": scenario(
        "F91",
        LOAD,
        "FAIL",
        "FW Update Staging task stopped answering during InbandLoad (last PercentComplete: 2)",
        task={"complete_after": 80, "error_polls": list(range(3, 40))},
    ),
    "stage_does_not_start": scenario(
        "F92", RESET, "FAIL", "Staging failed with incorrect error message", stubs={"stage_starts": False}
    ),
    "activation_fails": scenario(
        "F92",
        RESET,
        "FAIL",
        "FW Update Activation Failed : GPU wasn't reachable after reboot",
        stubs={"activate_ok": False, "activate_msg": "GPU wasn't reachable after reboot"},
    ),
    "verify_fails": scenario(
        "F92",
        RESET,
        "FAIL",
        "Update Verification Failed : FW_GPU_0",
        stubs={"verify_ok": False, "verify_msg": "FW_GPU_0"},
    ),
    # Setup checks.
    "command_empty": scenario("F93", {}, "FAIL", "HostDriverReloadCommand is empty in dut_info.json"),
    "host_not_configured": scenario(
        "F92", dict(RESET, HostCommandPrefix=""), "FAIL", "Host connection is not configured"
    ),
    "host_unreachable": scenario(
        "F92",
        RESET,
        "FAIL",
        "Host OS is not reachable: fake host: ssh: connect to host fakehost port 22",
        host={"always_down": True},
    ),
    "bad_timeout_setting": scenario(
        "F92", dict(RESET, HostCommandTimeout="soon"), "FAIL", "HostCommandTimeout and HostPerturbationStartPercent"
    ),
    # Which image is flashed.
    "flashes_backup_when_device_runs_default": scenario(
        "F92", RESET, "PASS", stubs={"installed": "default", "backup_configured": True}
    ),
    "flashes_default_when_device_runs_backup": scenario(
        "F92", RESET, "PASS", stubs={"installed": "backup", "backup_configured": True}
    ),
    "same_versions_without_backup_warns": scenario("F92", RESET, "PASS", stubs={"installed": "default"}),
    # Built-in SSH transport.
    "ssh_f94_host_reboot": scenario("F94", REBOOT, "PASS", host={"downtime": 2}, task={"complete_after": 80}, ssh=True),
    "ssh_host_unreachable": scenario(
        "F92",
        RESET,
        "FAIL",
        "Host OS is not reachable: SSHException: Error reading SSH protocol banner",
        host={"always_down": True},
        ssh=True,
    ),
    "ssh_auth_fails": scenario(
        "F92",
        dict(RESET, password="wrong"),
        "FAIL",
        "Host OS is not reachable: AuthenticationException: Authentication failed",
        ssh=True,
    ),
    "ssh_netrc_default_entry_not_used": scenario(
        "F92",
        RESET,
        "FAIL",
        "Host OS is not reachable: SSHException: No authentication methods available",
        ssh={"netrc_default_only": True},
    ),
    "ssh_reject_unknown_host": scenario(
        "F92",
        dict(RESET, HostKeyPolicy="reject"),
        "FAIL",
        f"Host OS is not reachable: SSHException: Server '[{SSH_ADDRESS}]:",
        ssh=True,
    ),
    "ssh_reject_known_host": scenario("F92", dict(RESET, HostKeyPolicy="reject"), "PASS", ssh={"known_hosts": True}),
    "ssh_host_key_changes_during_reboot": scenario(
        "F94",
        dict(REBOOT, HostBootWaitTime=3),
        "FAIL",
        "Host OS did not come back within 3 s: BadHostKeyException: Host key for server",
        host={"downtime": 1},
        task={"complete_after": 80},
        ssh={"rekey_when_down": True},
    ),
}


def write_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def read_lines(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def host_is_down(host_dir):
    try:
        with open(os.path.join(host_dir, "state.json")) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return False
    now, down_from = time.time(), state.get("down_from")
    return bool(state.get("always_down")) or (down_from is not None and down_from <= now < state["down_until"])


def setup_scenario(scenario_dir, config):
    workspace = os.path.join(scenario_dir, "workspace")
    shutil.copytree(TEMPLATES, workspace)
    host_dir = os.path.join(scenario_dir, "host")
    os.makedirs(host_dir)
    os.makedirs(os.path.join(scenario_dir, "home", ".ssh"))
    write_json(os.path.join(host_dir, "state.json"), config["host"])
    write_json(os.path.join(scenario_dir, "task.json"), config["task"])
    write_json(os.path.join(scenario_dir, "stubs.json"), config["stubs"])

    settings = dict(config["host_settings"])
    password = settings.pop("password", "secret")
    props = {
        "ConnectionIPAddress": "127.0.0.1",
        "ConnectionPort": "0",
        "SSHTunnelProtocol": "http",
        "AuthenticationRequired": False,
        "HostCommandPrefix": f"{sys.executable} {os.path.join(HARNESS, 'fake_host.py')} {host_dir}",
        "HostBootWaitTime": 30,
    }
    props.update(settings)
    dut = json.load(open(os.path.join(workspace, "dut_info.json")))
    for key, value in props.items():
        dut["properties"].setdefault(key, {})["value"] = value
    uri = json.load(open(os.path.join(workspace, "redfish_uri_config.json")))
    uri["GPU"].update(GPUMC="", BaseURI="/redfish/v1", GPUCheckURI="/Managers/BMC_0")
    uri["GPU_FWUpdate"]["exclude_targets_list"] = ["FW_CPLD_0"]
    write_json(os.path.join(workspace, "redfish_uri_config.json"), uri)
    runner = json.load(open(os.path.join(workspace, "test_runner.json")))
    runner.update(debug_mode=True, console_log=False, progress_bar=False)
    write_json(os.path.join(workspace, "test_runner.json"), runner)

    ssh_server = None
    netrc = "default\nlogin unused\npassword unused\n"
    if config["ssh"]:
        options = config["ssh"] if isinstance(config["ssh"], dict) else {}
        ssh_server = FakeSSHServer(
            command_argv=lambda command: [sys.executable, os.path.join(HARNESS, "fake_host.py"), host_dir, command],
            is_down=lambda: host_is_down(host_dir),
            address=SSH_ADDRESS,
            rekey_when_down=options.get("rekey_when_down", False),
        )
        for key, value in {
            "HostIPAddress": SSH_ADDRESS,
            "HostSSHPort": ssh_server.port,
            "HostCommandPrefix": "",
        }.items():
            dut["properties"].setdefault(key, {})["value"] = value
        if options.get("netrc_default_only"):
            netrc = f"default\nlogin root\npassword {password}\n"
        else:
            netrc = f"machine {SSH_ADDRESS}\nlogin root\npassword {password}\n" + netrc
        if options.get("known_hosts"):
            key = ssh_server.host_key
            with open(os.path.join(scenario_dir, "home", ".ssh", "known_hosts"), "w") as f:
                f.write(f"[{SSH_ADDRESS}]:{ssh_server.port} {key.get_name()} {key.get_base64()}\n")
    write_json(os.path.join(workspace, "dut_info.json"), dut)
    with open(os.path.join(workspace, ".netrc"), "w") as f:
        f.write(netrc)
    return ssh_server


def run_scenario(scenario_dir, config):
    ssh_server = setup_scenario(scenario_dir, config)
    env = dict(os.environ, CTAM_DIR=CTAM_DIR, PYTHONUNBUFFERED="1", HOME=os.path.join(scenario_dir, "home"))
    env.pop("SSH_AUTH_SOCK", None)  # no agent keys (and no security key prompts)
    start = time.monotonic()
    try:
        with open(os.path.join(scenario_dir, "stdout.log"), "w") as out:
            subprocess.run(
                [sys.executable, os.path.join(HARNESS, "stub_ctam.py"), scenario_dir, config["test_id"]],
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=600,
            )
    finally:
        if ssh_server:
            ssh_server.close()
    output = open(os.path.join(scenario_dir, "stdout.log")).read()
    row = re.search(rf"\|\s*{config['test_id']}\s*\|[^\n]*\|\s*(PASS|FAIL)\s*\|", output)
    reason = ""
    for path in glob.glob(os.path.join(scenario_dir, "workspace", "TestRuns", "*", "TestScore_*.json")):
        match = re.search(
            r'"(?:FailureReason|Failure Reason|failure_reason)"\s*:\s*"((?:[^"\\]|\\.)*)"', open(path).read()
        )
        if match:
            reason = json.loads(f'"{match.group(1)}"')
    # The test's log messages go to the OCPTV log, not to the console.
    logs = "".join(
        open(path).read()
        for path in glob.glob(os.path.join(scenario_dir, "workspace", "TestRuns", "*", "OCPTV_*.json"))
    )
    return dict(
        result=row.group(1) if row else "NO RESULT",
        reason=reason,
        output=output,
        logs=logs,
        seconds=time.monotonic() - start,
        commands=read_lines(os.path.join(scenario_dir, "host", "commands.log")),
        stub_calls=read_lines(os.path.join(scenario_dir, "stub_calls.log")),
    )


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_scenario(name, tmp_path):
    config = SCENARIOS[name]
    outcome = run_scenario(str(tmp_path), config)
    assert outcome["result"] == config["want_result"], outcome["output"][-3000:]
    assert config["want_reason"] in outcome["reason"]
    for marker in PARAMIKO_NOISE:
        assert marker not in outcome["output"]

    commands = [entry["command"] for entry in outcome["commands"]]
    staged = [call["image_type"] for call in outcome["stub_calls"] if call["call"] == "ctam_stage_fw"]
    verified = [call["image_type"] for call in outcome["stub_calls"] if call["call"] == "ctam_fw_update_verify"]
    if name == "f91_inband_load":
        assert commands.count(LOAD["HostInbandLoadCommand"]) > 3  # on every poll, not once
    if name in ("f92_device_reset", "transient_redfish_errors"):
        assert commands.count(RESET["HostDeviceResetCommand"]) == 1
    if name in ("f94_host_reboot", "ssh_f94_host_reboot"):
        assert "systemctl reboot" in commands and "Host is back after" in outcome["logs"]
    if name == "f94_reboot_command_fails":
        assert outcome["seconds"] < 60  # not blocked for HostCommandTimeout (600 s)
    if name == "f92_start_percent":
        assert re.search(r"Host perturbation DeviceReset \[\+\d+ s\] rc=0, task 50% complete", outcome["logs"])
    if name == "staging_fails_only_on_excluded_targets":
        assert "all failing components are in exclude_targets_list" in outcome["logs"]
    if name == "flashes_backup_when_device_runs_default":
        assert staged == verified == ["backup"]
    if name in ("flashes_default_when_device_runs_backup", "f92_device_reset"):
        assert staged == verified == ["default"]
    if name == "same_versions_without_backup_warns":
        assert staged == ["default"] and "cannot show that the update activated" in outcome["logs"]
