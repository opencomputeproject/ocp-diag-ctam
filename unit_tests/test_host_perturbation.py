"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: Unit tests of utils.host_perturbation.HostPerturbationRunner against a fake host.
"""

import pytest

from ocptv.output import LogSeverity
from utils.host_connection import HostCommandResult
from utils.host_perturbation import (
    DEVICE_RESET,
    HOST_REBOOT,
    INBAND_LOAD,
    HostPerturbationRunner,
    PerturbationEvent,
)


class FakeHost:
    """Stands in for HostConnection: tracks whether the host is up, and the waits the runner asks for."""

    def __init__(self, boot_wait_time=900):
        self.boot_wait_time = boot_wait_time
        self.up = True
        self.goes_down_on_reboot = True
        self.comes_back = True
        self.unreachable_waits = []
        self.reachable_waits = []
        self.last_probe = None

    def is_reachable(self, timeout=15):
        self.last_probe = HostCommandResult("exit 0", 0 if self.up else None, error="" if self.up else "refused")
        return self.up

    def wait_until_unreachable(self, timeout, interval=5):
        self.unreachable_waits.append(timeout)
        return not self.up

    def wait_until_reachable(self, timeout, interval=15):
        self.reachable_waits.append(timeout)
        if self.comes_back:
            self.up = True
        return self.is_reachable()


class Harness:
    def __init__(self, perturbation, results, host=None, **kwargs):
        """
        :param results: Exit statuses (or HostCommandResults) of the successive commands
        """
        self.host = host or FakeHost()
        self.results = list(results)
        self.commands = []
        self.logs = []
        self.runner = HostPerturbationRunner(
            perturbation, "the command", self.host, self.run_command, self.log, **kwargs
        )
        self.runner.start()

    def run_command(self, command, timeout):
        self.commands.append((command, timeout))
        result = self.results.pop(0)
        if not isinstance(result, HostCommandResult):
            result = HostCommandResult(command, result, stderr="" if result == 0 else "no such device")
        if command == "the command" and self.runner.perturbation is HOST_REBOOT and self.host.goes_down_on_reboot:
            self.host.up = False
        return result

    def log(self, severity, message):
        self.logs.append((severity, message))


def test_one_time_perturbation_runs_once():
    harness = Harness(DEVICE_RESET, [0], timeout_seconds=300)
    for percent in (0, 0, 20, 40):
        harness.runner.poll({"PercentComplete": percent})
    assert harness.commands == [("the command", 300)]
    assert harness.runner.ran and harness.runner.took_effect
    assert harness.runner.summary() == "DeviceReset: 1/1 runs took effect"
    assert harness.logs[0][0] == LogSeverity.INFO


def test_failed_command_does_not_take_effect():
    harness = Harness(DEVICE_RESET, [1])
    harness.runner.poll({"PercentComplete": 0})
    assert harness.runner.ran and not harness.runner.took_effect
    assert harness.runner.failure_detail() == "rc=1, stderr: no such device"
    assert harness.logs[0][0] == LogSeverity.WARNING


def test_failure_detail_falls_back_to_stdout():
    # Some tools report errors on stdout.
    stdout = "device 0: reset failed\ndevice 1: reset done\n"
    harness = Harness(DEVICE_RESET, [HostCommandResult("the command", 255, stdout=stdout)])
    harness.runner.poll({"PercentComplete": 0})
    assert harness.runner.failure_detail() == ("rc=255, stdout: device 0: reset failed / device 1: reset done")


def test_load_runs_on_every_poll_and_takes_effect_if_any_run_does():
    harness = Harness(INBAND_LOAD, [1, 0, 0])
    for percent in (0, 20, 40):
        harness.runner.poll({"PercentComplete": percent})
    assert len(harness.commands) == 3
    assert harness.runner.took_effect
    assert harness.runner.summary() == "InbandLoad: 2/3 runs took effect"


def test_start_percent_delays_the_perturbation():
    harness = Harness(DEVICE_RESET, [0], start_percent=20)
    for task in ({}, {"PercentComplete": None}, {"PercentComplete": "10"}, {"PercentComplete": 10}):
        harness.runner.poll(task)
    assert not harness.runner.ran
    harness.runner.poll({"PercentComplete": 20})
    assert harness.runner.ran and harness.runner.events[0].percent_complete == 20


def test_reboot_takes_effect_when_the_host_goes_down_and_waits_for_it():
    harness = Harness(HOST_REBOOT, [0], timeout_seconds=600)
    harness.host.comes_back = False
    harness.runner.poll({"PercentComplete": 0})
    assert harness.runner.took_effect and harness.runner.events[0].note == "host went down"
    assert 590 < harness.host.unreachable_waits[0] <= 600  # the rest of the command's timeout
    harness.runner.poll({"PercentComplete": 20})  # host still down: only checks, no new command
    assert len(harness.commands) == 1
    harness.host.up = True
    harness.runner.poll({"PercentComplete": 40})
    assert ("Host is back after" in harness.logs[-1][1]) and not harness.runner.host_lost
    harness.runner.stop()
    assert harness.host.reachable_waits == []  # already back


def test_reboot_still_down_at_stop_waits_for_boot_wait_time():
    harness = Harness(HOST_REBOOT, [0], host=FakeHost(boot_wait_time=900))
    harness.runner.poll({"PercentComplete": 0})
    harness.runner.stop()
    assert 890 < harness.host.reachable_waits[0] <= 900
    assert not harness.runner.host_lost
    harness.runner.stop()  # safe to call twice
    assert len(harness.host.reachable_waits) == 1


def test_host_that_never_comes_back_is_lost():
    harness = Harness(HOST_REBOOT, [0])
    harness.host.comes_back = False
    harness.runner.poll({"PercentComplete": 0})
    harness.runner.stop()
    assert harness.runner.host_lost and harness.runner.lost_reason == "refused"  # from the last check
    assert harness.logs[-1] == (LogSeverity.ERROR, "Host did not come back within 900 s: refused")


@pytest.mark.parametrize("rc", [0, 255, None])
def test_reboot_that_may_be_underway_is_watched_for_the_whole_timeout(rc):
    harness = Harness(HOST_REBOOT, [HostCommandResult("the command", rc)], timeout_seconds=600)
    harness.host.goes_down_on_reboot = False
    harness.runner.poll({"PercentComplete": 0})
    assert harness.host.unreachable_waits[0] > 590
    assert not harness.runner.took_effect
    assert harness.runner.failure_detail().startswith("host did not go down")


def test_reboot_command_that_fails_cleanly_is_not_watched_for_the_whole_timeout():
    harness = Harness(HOST_REBOOT, [127], timeout_seconds=600)
    harness.host.goes_down_on_reboot = False
    harness.runner.poll({"PercentComplete": 0})
    assert harness.host.unreachable_waits == [60]
    assert harness.runner.failure_detail() == "host did not go down (rc=127, stderr: no such device)"


def test_event_text():
    event = PerturbationEvent(12.4, HostCommandResult("c", None, error="did not finish within 5 s"), False, 40, "x")
    assert str(event) == "[+12 s] rc=None, task 40% complete, x, did not finish within 5 s"
