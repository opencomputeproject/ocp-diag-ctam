r"""
Copyright (c) Google LLC
This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Test Name:		CTAM Test Full Device Update With Host Reboot During Staging
:Test ID:		F94
:Group Name:	fw_update
:Score Weight:	10
:Spec Versions: ">= 1.0"

:Description:
    Firmware update denial of service check: rebooting the host OS while a full device firmware update is
    staging must not keep the update from completing. The test stages a bundle whose versions differ from the
    installed firmware (the backup image if the device already runs the default image), runs HostRebootCommand
    on the host once staging is in progress and waits for the host to come back, then activates the update
    with an AC power cycle and verifies the firmware versions. See "Host Perturbation Tests" in the README for
    the configuration.

:PASS Criteria:
    - Staging completes successfully despite the host reboot.
    - The host goes down within HostCommandTimeout of HostRebootCommand, while staging is in progress.
    - The host comes back within HostBootWaitTime.
    - The update activates and the firmware inventory matches the flashed bundle.

:FAIL Criteria:
    - HostRebootCommand or the host connection is not configured, or the host OS is not reachable.
    - Staging fails, or finishes before HostRebootCommand runs.
    - The host does not go down after HostRebootCommand, or does not come back within HostBootWaitTime.
    - Activation fails, or the firmware inventory does not match the flashed bundle.

:Usage 1:		python ctam.py -w ..\workspace -t F94
:Usage 2:		python ctam.py -w ..\workspace -t "CTAM Test Full Device Update With Host Reboot During Staging"

:Dependencies:

    .. code-block:: text

        <redfish_uri_config.json>         : Required - <UpdateURI>, <TaskServiceURI>, <GPUCheckURI>, <MultiPartPushUriSupport>
                                           Optional - <exclude_targets_list>, <HttpPushUriTargets>, <IsMultiPart>, <MultiPartFormData>

        <dut_info.json>                   : Required - <HostIPAddress> or <HostCommandPrefix>, <HostRebootCommand>, <FwActivationTimeMax>, <PowerOffWaitTime>, <PowerOnWaitTime>, <IdleWaitTimeAfterFirmwareUpdate>, <PowerOffCommand>, <PowerOnCommand>
                                           Optional - <HostSSHPort>, <HostSSHKeyFile>, <HostKeyPolicy>, <HostCommandTimeout>, <HostPerturbationStartPercent>, <HostBootWaitTime>, <SingleShotPowerCycle>, <SingleShotPowerCycleCommand>, <SingleShotPowerCycleTimeOut>

        <package_info.json>               : Required - GPU_FW_IMAGE <Path>, <Package>, <JSON>
                                           Optional - GPU_FW_IMAGE_BACKUP (an older bundle, flashed when the device already runs GPU_FW_IMAGE), <HasSignature>, <SignatureStructBytes>

        <redfish_response_messages.json>  : Required - <UpdateProgress_Message>
                                           Optional -  <LargeFWImageUpdate>
"""

from typing import List, Union
from tests.test_case import TestCase
from ocptv.output import TestResult
from tests.fw_update.fw_update_group_N._fw_update_group_N import (
    FWUpdateTestGroupN,
)
from utils.host_perturbation import HOST_REBOOT, HostPerturbationTest


class CTAMTestFullDeviceUpdateWithHostReboot(TestCase):
    """
    Verify that rebooting the host OS while a full device firmware update is staging does not keep the update from
    completing

    :param TestCase: super class for all test cases
    :type TestCase:
    """

    test_name: str = "CTAM Test Full Device Update With Host Reboot During Staging"
    test_id: str = "F94"
    score_weight: int = 10
    tags: List[str] = ["Host", "L3"]
    compliance_level: str = "L3"
    spec_versions: Union[str, List[str]] = ">= 1.0"

    def __init__(self, group: FWUpdateTestGroupN):
        """
        _summary_
        """
        super().__init__()
        self.group = group
        self.flow = None

    def setup(self):
        """
        set environment state for this test only
        """
        # call super first
        super().setup()

        # add custom setup here
        step1 = self.test_run().add_step(f"{self.__class__.__name__}  setup()...")
        with step1.scope():
            pass

    def run(self) -> TestResult:
        """
        actual test verification (see HostPerturbationTest)
        """
        self.flow = HostPerturbationTest(self, HOST_REBOOT)
        failure_reason = self.flow.run()

        # call super last to log result and score
        super().run()
        return self.result, failure_reason

    def teardown(self):
        """
        undo environment state change from setup() above, this function is called even if run() fails or raises exception
        """
        # add custom teardown here
        step1 = self.test_run().add_step(f"{self.__class__.__name__}  teardown()...")
        with step1.scope():
            if self.flow:
                # Waits for the host if a reboot took it down, even if run() raised.
                self.flow.stop()

        # call super teardown last
        super().teardown()
