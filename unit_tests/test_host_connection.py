"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: Unit tests of utils.host_connection: the command-prefix transport (run locally through
              "sh -c") and the built-in SSH transport (against fake_ssh_server.FakeSSHServer).
"""

import netrc
import time

import paramiko
import pytest

from fake_ssh_server import FakeSSHServer
from utils.host_connection import HostConnection


def connection(**settings):
    return HostConnection({key: {"value": value} for key, value in settings.items()})


def ssh_connection(server, tmp_path, password="secret", netrc_text=None, **settings):
    netrc_path = tmp_path / "netrc"
    if netrc_text is None:
        netrc_text = f"machine {server.address}\nlogin root\npassword {password}\n"
    netrc_path.write_text(netrc_text)
    config = {"HostIPAddress": {"value": server.address}, "HostSSHPort": {"value": server.port}}
    config.update({key: {"value": value} for key, value in settings.items()})
    return HostConnection(config, netrc.netrc(str(netrc_path)))


def write_known_hosts(home, server, key=None, hashed=False):
    name = f"[{server.address}]:{server.port}"
    if hashed:
        name = paramiko.HostKeys.hash_host(name)
    key = key or server.host_key
    lines = [
        "# comment",
        "@cert-authority *.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA",  # paramiko's loader fails on it
        "not a host key line",
        f"{name} {key.get_name()} {key.get_base64()}",
    ]
    (home / ".ssh" / "known_hosts").write_text("\n".join(lines) + "\n")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A home directory of the test's own: no known_hosts, no SSH keys and no SSH agent of the user."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    return home


@pytest.fixture
def server():
    server = FakeSSHServer()
    yield server
    server.close()


# --- configuration -------------------------------------------------------------------------------


def test_not_configured():
    host = connection()
    assert not host.is_configured
    result = host.run("true")
    assert result.rc is None and "not configured" in result.error


def test_bad_integer_setting_is_reported_when_used():
    host = connection(HostCommandPrefix="sh -c", HostSSHPort="twenty-two")
    assert host.port == 22  # the default, so that tests that do not use the host still run
    result = host.run("true")
    assert result.rc is None and "HostSSHPort must be an integer" in result.error


def test_bad_host_key_policy_is_reported_when_used():
    host = connection(HostCommandPrefix="sh -c", HostKeyPolicy="sometimes")
    result = host.run("true")
    assert result.rc is None and "HostKeyPolicy must be one of auto, reject, not 'sometimes'" in result.error


# --- command-prefix transport --------------------------------------------------------------------


def test_prefix_passes_the_command_as_one_argument():
    result = connection(HostCommandPrefix="sh -c").run("echo out; echo err >&2; exit 3")
    assert (result.rc, result.stdout, result.stderr, result.error) == (3, "out\n", "err\n", "")
    assert not result.ok


def test_prefix_timeout():
    start = time.monotonic()
    result = connection(HostCommandPrefix="sh -c").run("sleep 5", timeout=1)
    assert result.rc is None and result.error == "did not finish within 1 s"
    assert time.monotonic() - start < 4


def test_prefix_missing_wrapper():
    result = connection(HostCommandPrefix="/nonexistent/wrapper --flag").run("true")
    assert result.rc is None and result.error.startswith("cannot run /nonexistent/wrapper")


def test_probe_and_reachability():
    assert connection(HostCommandPrefix="sh -c").is_reachable()
    down = connection(HostCommandPrefix="false")  # "false 'exit 0'" exits 1, like ssh failing to connect
    assert not down.is_reachable()
    assert down.last_probe.rc == 1  # tells why the host does not answer
    assert down.wait_until_unreachable(timeout=5, interval=0)
    assert not down.wait_until_reachable(timeout=0, interval=0)


# --- built-in SSH transport ----------------------------------------------------------------------


def test_ssh_runs_commands_on_one_connection(server, tmp_path):
    host = ssh_connection(server, tmp_path)
    result = host.run("echo out; echo err >&2; exit 3", timeout=10)
    assert (result.rc, result.stdout, result.stderr, result.error) == (3, "out\n", "err\n", "")
    assert host.run("true", timeout=10).ok
    assert server.logins == 1
    host.close()


def test_ssh_command_gets_no_stdin(server, tmp_path):
    result = ssh_connection(server, tmp_path).run("cat; echo end", timeout=5)
    assert (result.rc, result.stdout) == (0, "end\n")


def test_ssh_timeout_covers_the_whole_command(server, tmp_path):
    # Output every 0.3 s never trips a per-read timeout; the command must still stop after 1 s.
    start = time.monotonic()
    result = ssh_connection(server, tmp_path).run("for i in 1 2 3 4 5 6 7 8 9 10; do echo $i; sleep 0.3; done", 1)
    assert result.rc is None and result.error == "did not finish within 1 s"
    assert result.stdout.startswith("1\n")
    assert time.monotonic() - start < 2.5


def test_ssh_timeout_when_the_command_closes_its_output_but_keeps_running(server, tmp_path):
    start = time.monotonic()
    result = ssh_connection(server, tmp_path).run("exec >&- 2>&-; sleep 5", timeout=1)
    assert result.rc is None and result.error == "did not finish within 1 s"
    assert time.monotonic() - start < 2.5


def test_ssh_large_stderr_does_not_stall_the_command(server, tmp_path):
    # More than paramiko's 2 MiB channel window on stderr before anything on stdout.
    result = ssh_connection(server, tmp_path).run("head -c 3000000 /dev/zero | tr '\\0' e >&2; echo done", 30)
    assert (result.rc, result.stdout, len(result.stderr)) == (0, "done\n", 3000000)


def test_ssh_host_down_is_reported_without_console_noise(server, tmp_path, capfd):
    server.is_down = lambda: True
    result = ssh_connection(server, tmp_path).run("true", timeout=5)
    assert result.rc is None and result.error.startswith("SSHException")
    assert server.refused == 1
    assert capfd.readouterr().err == ""


def test_ssh_reconnects_after_the_connection_drops(server, tmp_path):
    host = ssh_connection(server, tmp_path)
    assert host.run("true", timeout=10).ok
    assert server.drop_connections() == 1
    time.sleep(0.2)
    assert host.run("true", timeout=10).ok
    assert server.logins == 2


def test_ssh_wrong_password(server, tmp_path):
    result = ssh_connection(server, tmp_path, password="wrong").run("true", timeout=10)
    assert result.rc is None and result.error.startswith("AuthenticationException")


# --- built-in SSH transport: credentials and host keys --------------------------------------------


def test_ssh_does_not_log_in_with_the_netrc_default_entry(server, tmp_path):
    # The default entry usually holds the BMC credentials, which must not be sent to the host.
    host = ssh_connection(server, tmp_path, netrc_text="default\nlogin root\npassword secret\n")
    result = host.run("true", timeout=10)
    assert result.rc is None and result.error == "SSHException: No authentication methods available"
    assert server.passwords_tried == [] and server.logins == 0


def test_ssh_auto_accepts_a_new_host_then_only_its_key(server, tmp_path):
    host = ssh_connection(server, tmp_path)  # HostKeyPolicy defaults to auto
    assert host.run("true", timeout=10).ok
    server.drop_connections()
    time.sleep(0.2)
    assert host.run("true", timeout=10).ok  # the same key on the next connection
    server.host_key = paramiko.ECDSAKey.generate()  # e.g. the host was re-imaged while it rebooted
    server.drop_connections()
    time.sleep(0.2)
    result = host.run("true", timeout=10)
    assert result.rc is None and result.error.startswith("BadHostKeyException: Host key for server")
    assert server.logins == 2 and len(server.passwords_tried) == 2  # no password for the changed host


def test_ssh_auto_refuses_a_key_that_differs_from_known_hosts(server, tmp_path, home):
    write_known_hosts(home, server, key=paramiko.ECDSAKey.generate())
    result = ssh_connection(server, tmp_path).run("true", timeout=10)
    assert result.rc is None and result.error.startswith("BadHostKeyException")
    assert server.passwords_tried == []


def test_ssh_reject_refuses_a_host_not_in_known_hosts(server, tmp_path):
    result = ssh_connection(server, tmp_path, HostKeyPolicy="reject").run("true", timeout=10)
    assert result.rc is None
    assert result.error == f"SSHException: Server '[{server.address}]:{server.port}' not found in known_hosts"
    assert server.passwords_tried == []


@pytest.mark.parametrize("hashed", [False, True])
def test_ssh_reject_connects_to_a_host_in_known_hosts(server, tmp_path, home, hashed):
    write_known_hosts(home, server, hashed=hashed)
    host = ssh_connection(server, tmp_path, HostKeyPolicy="Reject")
    assert host.run("true", timeout=10).ok
    assert server.logins == 1
