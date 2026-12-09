"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: Runs commands on the host OS of the system under test.
"""

import logging
import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from typing import Optional

# A no-op accepted by POSIX shells, cmd.exe and PowerShell.
_NO_OP_COMMAND = "exit 0"

# Known host keys of the built-in SSH client: the OpenSSH file of the user running CTAM.
_KNOWN_HOSTS_FILE = os.path.join("~", ".ssh", "known_hosts")
# Values of HostKeyPolicy: what the built-in SSH client does with a host that is not in known_hosts.
_HOST_KEY_POLICIES = ("auto", "reject")

# Log channel of the built-in SSH client. paramiko logs failed connections, e.g. while the host reboots,
# with tracebacks from its own thread. They are already returned in HostCommandResult.error, so the
# NullHandler keeps them off the console unless logging is configured to show them.
_SSH_LOG_CHANNEL = "paramiko.transport.host_connection"
logging.getLogger(_SSH_LOG_CHANNEL).addHandler(logging.NullHandler())
# Built-in SSH client: bytes per channel read, and seconds between checks while a command is quiet.
_SSH_READ_SIZE = 32768
_SSH_POLL_INTERVAL = 0.1


def _text(output) -> str:
    """Returns captured output as text; TimeoutExpired holds bytes even in text mode."""
    if output is None:
        return ""
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output


def _load_known_hosts(host_keys) -> None:
    """
    Adds the keys of the known_hosts file to host_keys (a paramiko HostKeys). Lines that paramiko cannot
    parse, such as @cert-authority lines, are skipped: paramiko's own loader fails on them.
    """
    from paramiko.hostkeys import HostKeyEntry

    path = os.path.expanduser(_KNOWN_HOSTS_FILE)
    if not os.path.isfile(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith(("#", "@")):
                continue
            try:
                entry = HostKeyEntry.from_line(line)
            except Exception:
                continue
            if entry is not None:
                for name in entry.hostnames:
                    host_keys.add(name, entry.key.get_name(), entry.key)


class _AcceptNewHostKey:
    """
    HostKeyPolicy "auto" of the built-in SSH client: accepts the key of a host that is not in known_hosts, and
    keeps it, so that the later connections of the run (e.g. to the host back from a reboot) accept only that
    key. paramiko calls missing_host_key() for such a host and refuses the connection if it raises.
    """

    def __init__(self, accepted_keys: list):
        """
        :param accepted_keys: (host key name, key) of the keys accepted so far, extended here
        """
        self._accepted_keys = accepted_keys

    def missing_host_key(self, client, hostname, key) -> None:
        client.get_host_keys().add(hostname, key.get_name(), key)
        self._accepted_keys.append((hostname, key))


@dataclass
class HostCommandResult:
    """
    Outcome of a command run on the host OS.

    :param command: Command run on the host
    :param rc: Exit status, or None if the command could not be run or did not finish in time
    :param stdout: Standard output
    :param stderr: Standard error
    :param error: Why the command could not be run or did not finish, if so
    """

    command: str
    rc: Optional[int]
    stdout: str = ""
    stderr: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.rc == 0


class HostConnection:
    """
    Connection to the host OS of the system under test: the OS running on the host CPU, as opposed
    to the management controllers that CTAM talks to over Redfish. Tests use it to act in-band,
    e.g. to perturb the host while a firmware update is in progress.

    Commands go through one of two transports:

    * If HostCommandPrefix is set, the command is appended to it as a single argument and run
      locally, e.g. with "ssh -o BatchMode=yes root@myhost". Use it for jump hosts, SSH
      certificates, sshpass or any other wrapper.
    * Otherwise the built-in SSH client (paramiko) connects to HostIPAddress:HostSSHPort, with the
      credentials of the .netrc entry for HostIPAddress and/or HostSSHKeyFile. It checks the host's
      key against the user's known_hosts file. HostKeyPolicy says what to do with a host that is not
      in it: "auto" (default) accepts the host's key, then only that key for the rest of the run (e.g.
      once a rebooted host is back), and "reject" refuses to connect.

    Nothing connects until the first command, so runs that do not use the host are unaffected.
    """

    def __init__(self, dut_config: dict, net_rc=None):
        """
        :param dut_config: "properties" of dut_info.json
        :param net_rc: Parsed .netrc holding the host credentials, if any
        """

        def value(key, default):
            setting = dut_config.get(key, {}).get("value", default)
            return default if setting in (None, "") else setting

        def integer(key, default):
            # A bad optional setting must not keep tests that do not use the host from running.
            setting = value(key, default)
            try:
                return int(setting)
            except (TypeError, ValueError):
                self._config_errors.append(f"{key} must be an integer, not {setting!r}")
                return default

        self._config_errors = []
        self.ip_address = value("HostIPAddress", "")
        self.port = integer("HostSSHPort", 22)
        self.ssh_key_file = value("HostSSHKeyFile", None)
        policy = value("HostKeyPolicy", "auto")
        self.host_key_policy = str(policy).strip().lower()
        if self.host_key_policy not in _HOST_KEY_POLICIES:
            self._config_errors.append(f"HostKeyPolicy must be one of {', '.join(_HOST_KEY_POLICIES)}, not {policy!r}")
        self.command_prefix = value("HostCommandPrefix", "")
        self.boot_wait_time = integer("HostBootWaitTime", 900)
        # Outcome of the last reachability check, which tells why the host does not answer.
        self.last_probe: Optional[HostCommandResult] = None
        self._net_rc = net_rc
        self._client = None
        self._accepted_host_keys = []

    @property
    def is_configured(self) -> bool:
        """True if dut_info.json says how to reach the host."""
        return bool(self.command_prefix or self.ip_address)

    def run(self, command: str, timeout: int = 60) -> HostCommandResult:
        """
        Runs a command on the host. Never raises: if the command cannot be run or does not finish
        within the timeout, the result has rc None and says why in error.

        :param command: Command line for the host's shell
        :param timeout: Seconds to wait for the command
        :return: Outcome of the command
        :rtype: HostCommandResult
        """
        if not self.is_configured:
            return HostCommandResult(
                command, None, error="host connection is not configured (HostIPAddress or HostCommandPrefix)"
            )
        if self._config_errors:
            return HostCommandResult(command, None, error="; ".join(self._config_errors))
        if self.command_prefix:
            return self._run_with_prefix(command, timeout)
        return self._run_with_ssh(command, timeout)

    def probe(self, timeout: int = 15) -> HostCommandResult:
        """
        Runs a no-op command, to check that the host answers.

        :param timeout: Seconds to wait for the host to answer
        :return: Outcome of the no-op command
        :rtype: HostCommandResult
        """
        return self.run(_NO_OP_COMMAND, timeout=timeout)

    def is_reachable(self, timeout: int = 15) -> bool:
        """
        :param timeout: Seconds to wait for the host to answer
        :return: True if the host runs a no-op command within the timeout (see last_probe)
        """
        self.last_probe = self.probe(timeout)
        return self.last_probe.ok

    def wait_until_reachable(self, timeout: float, interval: int = 15) -> bool:
        """
        Waits for the host to answer, e.g. after a reboot.

        :param timeout: Maximum seconds to wait
        :param interval: Seconds between two checks
        :return: True if the host answered within the timeout
        """
        deadline = time.monotonic() + timeout
        while not self.is_reachable():
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)
        return True

    def wait_until_unreachable(self, timeout: float, interval: int = 5) -> bool:
        """
        Waits for the host to stop answering, e.g. after a reboot command. The host counts as down
        after two failed checks in a row, so that one slow answer is not mistaken for a reboot.

        :param timeout: Maximum seconds to wait
        :param interval: Seconds between two checks
        :return: True if the host stopped answering within the timeout
        """
        deadline = time.monotonic() + timeout
        failed_checks = 0
        while True:
            failed_checks = 0 if self.is_reachable() else failed_checks + 1
            if failed_checks >= 2:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)

    def close(self) -> None:
        """Closes the built-in SSH client, if connected."""
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _run_with_prefix(self, command: str, timeout: int) -> HostCommandResult:
        argv = shlex.split(self.command_prefix) + [command]
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as e:
            return HostCommandResult(
                command, None, _text(e.stdout), _text(e.stderr), f"did not finish within {timeout} s"
            )
        except OSError as e:
            return HostCommandResult(command, None, error=f"cannot run {argv[0]}: {e}")
        return HostCommandResult(command, completed.returncode, completed.stdout, completed.stderr)

    def _run_with_ssh(self, command: str, timeout: int) -> HostCommandResult:
        # The timeout covers the whole command. paramiko's own timeouts only bound each read, and its
        # recv_exit_status() waits forever, so poll the channel against a deadline instead.
        deadline = time.monotonic() + timeout
        out, err = bytearray(), bytearray()
        try:
            client = self._ssh_client(timeout)
            channel = client.get_transport().open_session(timeout=timeout)
            channel.exec_command(command)
            channel.shutdown_write()  # No stdin, like the prefix transport.
            while True:
                # Drain both streams as data arrives: an unread stream would fill the channel window
                # and stall the command.
                received = False
                while channel.recv_ready():
                    out += channel.recv(_SSH_READ_SIZE)
                    received = True
                while channel.recv_stderr_ready():
                    err += channel.recv_stderr(_SSH_READ_SIZE)
                    received = True
                if channel.exit_status_ready():  # Also set when the channel closes without a status.
                    break
                if time.monotonic() >= deadline:
                    channel.close()
                    return HostCommandResult(
                        command, None, _text(bytes(out)), _text(bytes(err)), f"did not finish within {timeout} s"
                    )
                if not received:
                    time.sleep(_SSH_POLL_INTERVAL)
            while channel.recv_ready():
                out += channel.recv(_SSH_READ_SIZE)
            while channel.recv_stderr_ready():
                err += channel.recv_stderr(_SSH_READ_SIZE)
            rc = channel.recv_exit_status()
            channel.close()
        except Exception as e:  # paramiko, socket and timeout errors
            # Reconnect on the next command, e.g. once a rebooted host is back.
            self.close()
            return HostCommandResult(command, None, _text(bytes(out)), _text(bytes(err)), f"{type(e).__name__}: {e}")
        if rc == -1:
            # The channel closed without an exit status, e.g. because the host went down.
            self.close()
            return HostCommandResult(
                command, None, _text(bytes(out)), _text(bytes(err)), "connection closed without an exit status"
            )
        return HostCommandResult(command, rc, _text(bytes(out)), _text(bytes(err)))

    def _ssh_client(self, timeout: int):
        transport = self._client.get_transport() if self._client else None
        if transport is not None and transport.is_active():
            return self._client
        self.close()
        import paramiko  # Only the built-in SSH transport needs paramiko.

        username = password = None
        # Only the entry of the host itself: netrc.authenticators() would fall back to the "default" entry,
        # which usually holds the BMC credentials.
        credentials = self._net_rc.hosts.get(self.ip_address) if self._net_rc else None
        if credentials:
            username, _, password = credentials
        client = paramiko.SSHClient()
        client.set_log_channel(_SSH_LOG_CHANNEL)
        host_keys = client.get_host_keys()
        _load_known_hosts(host_keys)
        for name, key in self._accepted_host_keys:
            host_keys.add(name, key.get_name(), key)
        if self.host_key_policy == "reject":
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            client.set_missing_host_key_policy(_AcceptNewHostKey(self._accepted_host_keys))
        try:
            client.connect(
                self.ip_address,
                port=self.port,
                username=username,
                password=password or None,
                key_filename=self.ssh_key_file,
                timeout=timeout,
                banner_timeout=timeout,
                auth_timeout=timeout,
            )
        except Exception:
            client.close()  # Stops the transport thread of a connection that failed after the handshake.
            raise
        self._client = client
        return client
