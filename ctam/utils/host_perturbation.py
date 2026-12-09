"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: Shared flow of the host perturbation tests (F91-F94). Each test perturbs the host OS of the
              system under test in one way (an in-band load, a device reset, a driver reload or a host
              reboot) while a full device firmware update is staging, then activates and verifies the update.
"""

import os
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

from ocptv.output import LogSeverity, TestResult

from utils.host_connection import HostCommandResult, HostConnection

# A reboot command that fails cleanly (e.g. command not found) is not taking the host down: watch for the host
# going down only this long instead of the whole HostCommandTimeout.
_FAILED_REBOOT_WATCH_SECONDS = 60
# Watch for the host going down at least this long, even if the reboot command used up its timeout.
_MIN_REBOOT_WATCH_SECONDS = 30
# Exit statuses of a reboot command that leave a reboot possible: 0, and 255 when ssh loses the connection.
_REBOOT_MAY_BE_UNDERWAY = (0, 255)
# Last characters of a failed command's output kept in the logs and the failure reason.
_OUTPUT_TAIL = 300


@dataclass(frozen=True)
class Perturbation:
    """
    One way of perturbing the host OS, tested by one test.

    :param name: Name used in logs
    :param config_key: dut_info.json property holding the host command
    :param repeat: Run the command on every poll while staging is in progress (a load), instead of once
    :param expect_disconnect: The command takes the host down (a reboot): it takes effect if the host goes
                              down, and the test waits for the host to come back
    """

    name: str
    config_key: str
    repeat: bool = False
    expect_disconnect: bool = False


INBAND_LOAD = Perturbation("InbandLoad", "HostInbandLoadCommand", repeat=True)
DEVICE_RESET = Perturbation("DeviceReset", "HostDeviceResetCommand")
DRIVER_RELOAD = Perturbation("DriverReload", "HostDriverReloadCommand")
HOST_REBOOT = Perturbation("HostReboot", "HostRebootCommand", expect_disconnect=True)


def _tail(text: str) -> str:
    """The end of a command's output on one line, for logs and failure reasons."""
    return " / ".join(line.strip() for line in text.splitlines() if line.strip())[-_OUTPUT_TAIL:]


def _detail(result: HostCommandResult) -> str:
    """Why a host command failed, for logs and failure reasons."""
    if result.error:
        return result.error
    detail = f"rc={result.rc}"
    # Some tools report errors on stdout.
    if result.stderr.strip():
        detail += f", stderr: {_tail(result.stderr)}"
    elif result.stdout.strip():
        detail += f", stdout: {_tail(result.stdout)}"
    return detail


@dataclass
class PerturbationEvent:
    """
    A run of the perturbation command.

    :param elapsed: Seconds since HostPerturbationRunner.start()
    :param result: Outcome of the command
    :param effective: The command took effect (see HostPerturbationRunner)
    :param percent_complete: PercentComplete of the task when the command ran, if known
    :param note: Extra detail for the log
    """

    elapsed: float
    result: HostCommandResult
    effective: bool
    percent_complete: Optional[int] = None
    note: str = ""

    def __str__(self) -> str:
        text = f"[+{self.elapsed:.0f} s] rc={self.result.rc}"
        if self.percent_complete is not None:
            text += f", task {self.percent_complete}% complete"
        if self.note:
            text += f", {self.note}"
        if not self.result.ok:
            text += f", {_detail(self.result)}"
        return text


class HostPerturbationRunner:
    """
    Perturbs the host OS while an operation, such as firmware staging, is in progress. Call start() right
    before the operation, poll() each time the operation is found still in progress (e.g. as the on_poll
    callback of ctam_monitor_task), and stop() once it is over.

    * The perturbation starts at the first poll where the task's PercentComplete reaches start_percent.
    * A one-time perturbation runs its command once. A repeated one (a load) runs it on every poll.
    * A command takes effect if it exits 0, or, for a perturbation that takes the host down, if the host goes
      down. While the host is down, poll() only checks whether it is back, and stop() waits for it for up to
      HostBootWaitTime.

    Commands that fail are logged, not raised: the test decides what they mean.
    """

    def __init__(
        self,
        perturbation: Perturbation,
        command: str,
        host: HostConnection,
        run_command: Callable[[str, int], HostCommandResult],
        log: Callable[[LogSeverity, str], None],
        timeout_seconds: int = 300,
        start_percent: int = 0,
    ):
        """
        :param perturbation: What the command does to the host
        :param command: Host command
        :param host: Connection used to check whether the host is up
        :param run_command: Runs and logs a host command, e.g. CompToolDut.run_host_command
        :param log: Logs a message, e.g. TestRun.add_log
        :param timeout_seconds: Timeout of each command, and how long a reboot has to take the host down
        :param start_percent: PercentComplete of the task at which the perturbation starts
        """
        self.perturbation = perturbation
        self.command = command
        self.host = host
        self.timeout_seconds = timeout_seconds
        self.start_percent = start_percent
        self.events: List[PerturbationEvent] = []
        # The host did not come back from a reboot within HostBootWaitTime, and why.
        self.host_lost = False
        self.lost_reason = ""
        self._run_command = run_command
        self._log = log
        self._start_time = None
        self._host_down_since = None
        self._stopped = False

    @property
    def ran(self) -> bool:
        """The command ran at least once."""
        return bool(self.events)

    @property
    def took_effect(self) -> bool:
        """At least one run of the command took effect."""
        return any(event.effective for event in self.events)

    def start(self) -> None:
        """Starts the clock of the [+N s] in the logs."""
        self._start_time = time.monotonic()

    def poll(self, task: Optional[dict] = None) -> None:
        """
        Runs the command if it is due, or checks whether the host is back from a reboot.

        :param task: Latest JSON of the task in progress
        """
        if self._stopped or self.host_lost:
            return
        if self._host_down_since is not None:
            self._check_host_back()
            return
        if self.events and not self.perturbation.repeat:
            return
        percent = (task or {}).get("PercentComplete")
        if not self.events and self.start_percent:
            if not isinstance(percent, (int, float)) or percent < self.start_percent:
                return
        self._run(percent)

    def stop(self) -> None:
        """Waits for the host if a reboot took it down. Safe to call twice."""
        if self._stopped:
            return
        self._stopped = True
        if self._host_down_since is None or self.host_lost:
            return
        remaining = max(0.0, self.host.boot_wait_time - (time.monotonic() - self._host_down_since))
        self._log(LogSeverity.INFO, f"Waiting up to {remaining:.0f} s for the host to come back")
        if self.host.wait_until_reachable(timeout=remaining):
            self._log(LogSeverity.INFO, f"Host is back after {time.monotonic() - self._host_down_since:.0f} s")
            self._host_down_since = None
        else:
            self._lose_host()

    def summary(self) -> str:
        """
        :return: How many runs of the command took effect
        """
        effective = sum(1 for event in self.events if event.effective)
        return f"{self.perturbation.name}: {effective}/{len(self.events)} runs took effect"

    def failure_detail(self) -> str:
        """
        :return: Why the last run did not take effect
        """
        event = self.events[-1]
        if self.perturbation.expect_disconnect:
            return f"{event.note} ({_detail(event.result)})"
        return _detail(event.result)

    def _run(self, percent) -> None:
        started = time.monotonic()
        result = self._run_command(self.command, self.timeout_seconds)
        if not self.perturbation.expect_disconnect:
            self._record(result, result.ok, percent)
            return
        # The exit status of a reboot command alone does not tell, as the reboot may cut the connection first:
        # the command takes effect if the host goes down within the timeout of the command.
        watch = self.timeout_seconds - (time.monotonic() - started)
        if result.rc is not None and result.rc not in _REBOOT_MAY_BE_UNDERWAY:
            watch = min(watch, _FAILED_REBOOT_WATCH_SECONDS)
        if self.host.wait_until_unreachable(timeout=max(watch, _MIN_REBOOT_WATCH_SECONDS)):
            self._host_down_since = time.monotonic()
            self._record(result, True, percent, "host went down")
        else:
            self._record(result, False, percent, "host did not go down")

    def _check_host_back(self) -> None:
        down_for = time.monotonic() - self._host_down_since
        if self.host.is_reachable():
            self._host_down_since = None
            self._log(LogSeverity.INFO, f"Host is back after {down_for:.0f} s")
        elif down_for > self.host.boot_wait_time:
            self._lose_host()

    def _lose_host(self) -> None:
        self.host_lost = True
        # The last check tells why, e.g. the host is still down, or it is up with another host key.
        probe = self.host.last_probe
        self.lost_reason = _detail(probe) if probe and not probe.ok else ""
        message = f"Host did not come back within {self.host.boot_wait_time} s"
        self._log(LogSeverity.ERROR, f"{message}: {self.lost_reason}" if self.lost_reason else message)

    def _record(self, result, effective, percent=None, note="") -> None:
        elapsed = time.monotonic() - self._start_time if self._start_time is not None else 0.0
        event = PerturbationEvent(elapsed, result, effective, percent, note)
        self.events.append(event)
        severity = LogSeverity.INFO if effective else LogSeverity.WARNING
        self._log(severity, f"Host perturbation {self.perturbation.name} {event}")


class HostPerturbationTest:
    """
    The run() and teardown() of a host perturbation test:

    1. Check the setup: the host command, the host connection, and that the host answers.
    2. Pick the image to flash: one whose versions differ from the installed firmware, so that the final version
       check shows that the update activated. That is the backup image when the device already runs the
       default one.
    3. Start the perturbation runner and staging.
    4. Perturb the host while staging is in progress, then judge staging and the perturbation.
    5. Activate the update with an AC power cycle.
    6. Verify the firmware inventory against the flashed image.

    :param test: The TestCase; its result, score and measurements are set here
    :param perturbation: What to do to the host
    """

    def __init__(self, test, perturbation: Perturbation):
        self.test = test
        self.perturbation = perturbation
        self.runner: Optional[HostPerturbationRunner] = None
        self.image_type = "default"
        self._command = ""
        self._timeout_seconds = 300
        self._start_percent = 0
        self._task_id = None

    def run(self) -> str:
        """
        Runs the steps above and sets the result and score of the test.

        :return: Why the test failed, or "" if it passed
        """
        test = self.test
        steps = (
            self._check_setup,
            self._pick_image,
            self._start_staging,
            self._stage_under_perturbation,
            self._activate,
            self._verify,
        )
        failure_reason = ""
        for number, step_function in enumerate(steps, 1):
            step = test.test_run().add_step(f"{test.__class__.__name__} run(), step{number}")  # type: ignore
            with step.scope():
                failure_reason = step_function(step)
                if failure_reason:
                    step.add_log(LogSeverity.ERROR, f"{test.test_id} : {failure_reason}")
            if failure_reason:
                break
        test.result = TestResult.FAIL if failure_reason else TestResult.PASS
        if test.result == TestResult.PASS:
            test.score = test.score_weight
        test.test_status = not failure_reason
        return failure_reason

    def stop(self) -> None:
        """For teardown: waits for the host if a reboot took it down, even if run() raised."""
        if self.runner:
            self.runner.stop()

    def _check_setup(self, step) -> str:
        test = self.test
        config = test.dut().dut_config
        key = self.perturbation.config_key
        self._command = str(config.get(key, {}).get("value") or "").strip()
        if not self._command:
            return f"{key} is empty in dut_info.json"
        try:
            self._timeout_seconds = int(config.get("HostCommandTimeout", {}).get("value", 300))
            self._start_percent = int(config.get("HostPerturbationStartPercent", {}).get("value", 0))
        except (TypeError, ValueError):
            return "HostCommandTimeout and HostPerturbationStartPercent in dut_info.json must be integers"
        if self._timeout_seconds <= 0 or not 0 <= self._start_percent <= 100:
            return "HostCommandTimeout must be positive and HostPerturbationStartPercent within 0-100"
        host = test.dut().host
        if not host.is_configured:
            return "Host connection is not configured (HostIPAddress or HostCommandPrefix in dut_info.json)"
        probe = host.probe()
        if not probe.ok:
            return f"Host OS is not reachable: {probe.error or probe.stderr.strip() or f'rc={probe.rc}'}"
        step.add_log(LogSeverity.INFO, f"{test.test_id} : Host OS reachable, {key}: {self._command}")
        return ""

    def _pick_image(self, step) -> str:
        test = self.test
        ifc = test.group.fw_update_ifc
        same_as_default, _ = ifc.ctam_fw_update_precheck(image_type="default")
        if not same_as_default:
            self.image_type = "default"
            step.add_log(LogSeverity.INFO, f"{test.test_id} : Installed firmware differs from the default image")
            return ""
        backup = ifc.get_JSONFWFilePayload_file(image_type="backup")
        if backup and os.path.isfile(backup):
            same_as_backup, _ = ifc.ctam_fw_update_precheck(image_type="backup")
            if not same_as_backup:
                self.image_type = "backup"
                step.add_log(
                    LogSeverity.INFO,
                    f"{test.test_id} : Installed firmware matches the default image, flashing the backup image",
                )
                return ""
        self.image_type = "default"
        step.add_log(
            LogSeverity.WARNING,
            f"{test.test_id} : Installed firmware already matches the image to flash, so the final version check "
            "cannot show that the update activated. Configure GPU_FW_IMAGE_BACKUP with an older bundle.",
        )
        return ""

    def _start_staging(self, step) -> str:
        test = self.test
        # Logs at run level: the runner keeps logging while the next step monitors staging.
        self.runner = HostPerturbationRunner(
            self.perturbation,
            self._command,
            test.dut().host,
            test.dut().run_host_command,
            test.test_run().add_log,
            timeout_seconds=self._timeout_seconds,
            start_percent=self._start_percent,
        )
        self.runner.start()
        status, status_msg, task_id, _ = test.group.fw_update_ifc.ctam_stage_fw(
            image_type=self.image_type, wait_for_stage_completion=False
        )
        if not status or task_id in (None, ""):
            return status_msg or "FW Update Staging did not start"
        self._task_id = task_id
        step.add_log(
            LogSeverity.INFO, f"{test.test_id} : FW Update Staging Started ({self.image_type} image), task {task_id}"
        )
        return ""

    def _stage_under_perturbation(self, step) -> str:
        test = self.test
        ifc = test.group.fw_update_ifc
        name = self.perturbation.name
        staging_start_time = time.time()
        try:
            staged, task = ifc.ctam_monitor_task(self._task_id, on_poll=self.runner.poll)
        finally:
            # Taken before stop(), so that waiting for a rebooting host does not count as staging.
            test.staging_time = round(time.time() - staging_start_time, 2)
            self.runner.stop()
        if not staged and ifc.ctam_stage_task_failed_only_on_excluded_targets(task):
            step.add_log(
                LogSeverity.WARNING,
                "Task Exception but all failing components are in exclude_targets_list — treating staging as success.",
            )
            staged = True
        test.staging_status = staged
        step.add_log(
            LogSeverity.INFO,
            f"{test.test_id} : Staging took {test.staging_time} s under host perturbation ({self.runner.summary()})",
        )
        baseline = test.measurements.get("F0", {}) if getattr(test, "measurements", None) else {}
        if baseline.get("test_status") and baseline.get("staging_time"):
            step.add_log(
                LogSeverity.INFO,
                f"{test.test_id} : Staging took {baseline['staging_time']} s without host perturbation (F0)",
            )
        failure_reason = ""
        if not staged:
            if task.get("TaskState") in (None, "Running"):
                # ctam_monitor_task gave up after consecutive failed polls.
                failure_reason = (
                    f"FW Update Staging task stopped answering during {name} "
                    f"(last PercentComplete: {task.get('PercentComplete')})"
                )
            else:
                failure_reason = (
                    f"FW Update Staging failed during {name}: "
                    f"TaskState={task.get('TaskState')}, TaskStatus={task.get('TaskStatus')}"
                )
        elif not self.runner.ran:
            failure_reason = f"Staging finished before {name} started"
            if self._start_percent:
                failure_reason += f" (HostPerturbationStartPercent {self._start_percent})"
        elif not self.runner.took_effect:
            failure_reason = f"{name} did not take effect while staging was in progress: {self.runner.failure_detail()}"
        elif self.runner.host_lost:
            failure_reason = f"Host OS did not come back within {test.dut().host.boot_wait_time} s"
            if self.runner.lost_reason:
                failure_reason += f": {self.runner.lost_reason}"
        if failure_reason:
            test.staging_failure_reason = failure_reason
            return failure_reason
        step.add_log(LogSeverity.INFO, f"{test.test_id} : FW Update Staged")
        return ""

    def _activate(self, step) -> str:
        test = self.test
        status, status_msg, activation_time = test.group.fw_update_ifc.ctam_activate_ac()
        test.activation_time = round(activation_time, 2)
        test.activation_status = status
        test.activation_failure_reason = status_msg
        if not status:
            return f"FW Update Activation Failed : {status_msg}" if status_msg else "FW Update Activation Failed"
        step.add_log(LogSeverity.INFO, f"{test.test_id} : FW Update Activate")
        return ""

    def _verify(self, step) -> str:
        test = self.test
        status, status_msg = test.group.fw_update_ifc.ctam_fw_update_verify(image_type=self.image_type)
        if not status:
            return f"Update Verification Failed : {status_msg}"
        step.add_log(LogSeverity.INFO, f"{test.test_id} : Update Verification Completed ({self.image_type} image)")
        return ""
