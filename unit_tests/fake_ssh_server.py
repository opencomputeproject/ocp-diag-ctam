"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: SSH server for the unit tests. It runs each exec request as a local command and streams the
              command's stdout, stderr and exit status back, so HostConnection's built-in SSH transport can
              be tested without a host. It can also play a host that is down: while is_down() is true it
              accepts TCP connections and closes them at once (like a host whose SSH service is not up), and
              it drops the open connections when the host goes down.
"""

import logging
import socket
import subprocess
import threading
import time

import paramiko

# Keep the server's own paramiko errors (e.g. a client that disconnects) out of the test output.
_LOG_CHANNEL = "paramiko.transport.fake_ssh_server"
logging.getLogger(_LOG_CHANNEL).addHandler(logging.NullHandler())


class FakeSSHServer:
    """
    :param username: Accepted user
    :param password: Accepted password
    :param command_argv: Maps an exec request to the local argv to run (default: /bin/sh -c COMMAND)
    :param is_down: Returns True while the host is down
    :param address: Address to listen on
    :param rekey_when_down: Take a new host key each time the host goes down, like a host re-imaged during a
                            reboot
    """

    def __init__(
        self,
        username="root",
        password="secret",
        command_argv=None,
        is_down=None,
        address="127.0.0.1",
        rekey_when_down=False,
    ):
        self.username = username
        self.password = password
        self.command_argv = command_argv or (lambda command: ["/bin/sh", "-c", command])
        self.is_down = is_down or (lambda: False)
        self.rekey_when_down = rekey_when_down
        self.host_key = paramiko.ECDSAKey.generate()
        self.logins = 0  # successful authentications
        self.passwords_tried = []  # passwords of all the password authentication attempts
        self.refused = 0  # connections closed at once while the host was down
        self.commands = []
        self._transports = []
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._listener = socket.socket()
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind((address, 0))
        self._listener.listen(16)
        self._listener.settimeout(0.2)
        self.address = address
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self._drop_when_down, daemon=True).start()

    def close(self):
        self._stopped.set()
        self._listener.close()
        self.drop_connections()

    def drop_connections(self):
        """Closes the open connections, e.g. because the host went down."""
        with self._lock:
            transports, self._transports = self._transports, []
        for transport in transports:
            transport.close()
        return len(transports)

    def _accept(self):
        while not self._stopped.is_set():
            try:
                conn, _ = self._listener.accept()
            except (socket.timeout, OSError):
                continue
            if self.is_down():
                self.refused += 1
                conn.close()
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        transport = paramiko.Transport(conn)
        transport.set_log_channel(_LOG_CHANNEL)
        transport.add_server_key(self.host_key)
        with self._lock:
            self._transports.append(transport)
        try:
            transport.start_server(server=_Interface(self))
        except Exception:
            transport.close()

    def _drop_when_down(self):
        was_down = False
        while not self._stopped.is_set():
            down = self.is_down()
            if down:
                self.drop_connections()
                if self.rekey_when_down and not was_down:
                    self.host_key = paramiko.ECDSAKey.generate()
            was_down = down
            time.sleep(0.05)


class _Interface(paramiko.ServerInterface):
    def __init__(self, server):
        self.server = server

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        self.server.passwords_tried.append(password)
        if username == self.server.username and password == self.server.password:
            self.server.logins += 1
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        command = command.decode()
        self.server.commands.append(command)
        threading.Thread(target=_run, args=(channel, self.server.command_argv(command)), daemon=True).start()
        return True


def _run(channel, argv):
    time.sleep(0.02)  # Let the transport acknowledge the exec request first.
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def pump(stream, send):
        for chunk in iter(lambda: stream.read1(32768), b""):
            try:
                send(chunk)
            except Exception:  # The client went away.
                return

    pumps = [
        threading.Thread(target=pump, args=(proc.stdout, channel.sendall), daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, channel.sendall_stderr), daemon=True),
    ]
    for thread in pumps:
        thread.start()
    while proc.poll() is None:
        if channel.closed:  # The client gave up on the command.
            proc.kill()
        time.sleep(0.02)
    for thread in pumps:
        thread.join(timeout=5)
    try:
        channel.send_exit_status(proc.returncode)
        channel.close()
    except Exception:
        pass
