"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: Test stand-in for CTAM's internal_interfaces hook. fw_update_ifc.py uses
              internal_interfaces.fw_update_ifc_int.FwUpdateIfcInt as the metaclass of FWUpdateIfc when it
              exists. The scenarios use it to replace the steps that need a real device (precheck, payload
              lookup, upload, AC cycle, version check) with stubs, so that the host perturbation tests run end to
              end against the fake Redfish task server and the fake host.

$HOST_PERTURBATION_HARNESS_DIR/stubs.json configures the stubs:
  installed: image the device runs: "default", "backup" or anything else (default: neither)
  backup_configured: GPU_FW_IMAGE_BACKUP points to a file
  stage_starts, activate_ok, activate_msg, verify_ok, verify_msg: outcomes of the steps
Calls are appended to $HOST_PERTURBATION_HARNESS_DIR/stub_calls.log.
"""

import json
import os
import time

_DIR = os.environ["HOST_PERTURBATION_HARNESS_DIR"]


def _config():
    with open(os.path.join(_DIR, "stubs.json")) as f:
        return json.load(f)


def _record(name, **kwargs):
    with open(os.path.join(_DIR, "stub_calls.log"), "a") as f:
        f.write(json.dumps({"t": time.time(), "call": name, **kwargs}) + "\n")


def _precheck(self, image_type="default"):
    _record("ctam_fw_update_precheck", image_type=image_type)
    return _config().get("installed") == image_type, ""  # True: no update needed


def _payload_file(self, image_type="default", corrupted_component_id=None):
    if image_type == "backup" and not _config().get("backup_configured"):
        return os.path.join(_DIR, "workspace", "")
    path = os.path.join(_DIR, f"{image_type}.fwpkg")
    open(path, "a").close()
    return path


def _stage(self, partial=0, image_type="default", wait_for_stage_completion=True, **kwargs):
    _record("ctam_stage_fw", image_type=image_type, wait_for_stage_completion=wait_for_stage_completion)
    if not _config().get("stage_starts", True):
        return False, "Staging failed with incorrect error message", None, 0
    return True, "", "1", 0


def _activate(self, gpu_check=True, fwupd_hyst_wait=True):
    _record("ctam_activate_ac")
    config = _config()
    return config.get("activate_ok", True), config.get("activate_msg", ""), 12.5


def _verify(self, image_type="default", corrupted_component_id=None, specific_targets=[], version_check=True):
    _record("ctam_fw_update_verify", image_type=image_type)
    config = _config()
    return config.get("verify_ok", True), config.get("verify_msg", "")


class FwUpdateIfcInt(type):
    def __new__(mcls, name, bases, namespace):
        namespace.update(
            ctam_fw_update_precheck=_precheck,
            get_JSONFWFilePayload_file=_payload_file,
            ctam_stage_fw=_stage,
            ctam_activate_ac=_activate,
            ctam_fw_update_verify=_verify,
        )
        return super().__new__(mcls, name, bases, namespace)
