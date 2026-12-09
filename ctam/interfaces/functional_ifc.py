"""
Copyright (c) Microsoft Corporation
Copyright (c) NVIDIA CORPORATION

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

"""
from operator import contains
import os
import json
import subprocess
import time
import ast
import shlex
import shutil
import glob
from datetime import datetime
from typing import Optional, List
import ocptv.output as tv
from ocptv.output import LogSeverity

from interfaces.comptool_dut import CompToolDut
from utils.fwpkg_utils import FwpkgSignature, PLDMFwpkg, PLDMUnpack

class FunctionalIfc:
    """
    This super class primarily provides access to the DUT.  It should NOT be used as a collection of miscellaneous
    items.  Create additional focused subclasses from this one.
    """

    _dut: CompToolDut | None = None
    _test_run: Optional[tv.TestRun] = None  # OCP TestRun

    @staticmethod
    def SetUpAssociations(testrun: tv.TestRun, dut: CompToolDut):
        """
        The test framework will instance interfaces first, and then this class static method is used
        to create the class associations.

        :param dut: device under test
        :type dut: CompToolDut
        """
        FunctionalIfc._test_run = testrun
        FunctionalIfc._dut = dut

    @staticmethod
    def dut() -> CompToolDut:
        """
        Robustness check to ensure associations have been setup before used at runtime

        :raises NotImplementedError: missed setup
        :return: active dut
        :rtype: CompToolDut
        """
        if FunctionalIfc._dut:
            return FunctionalIfc._dut
        else:
            raise NotImplementedError(f"need to call FunctionalIfc.SetUpAssociations")

    @staticmethod
    def test_run() -> tv.TestRun:
        """
        Robustness check to ensure associations have been setup before used at runtime

        :raises NotImplementedError: missed setup
        :return: active dut
        :rtype: CompToolDut
        """
        if FunctionalIfc._test_run:
            return FunctionalIfc._test_run
        else:
            raise NotImplementedError(f"need to call FunctionalIfc.SetUpAssociations")

    def __init__(self):
        """
        Default init for now
        """
        pass

    def ctam_get_component_to_be_corrupted(self, VendorProvidedBundle=True):
        """
        :Description:                   It will check the package_info.json for CorruptComponentIdentifier.
                                        If both corrupt package and CorruptComponentIdentifier are not provided,
                                        it'll find the first updatable element from firmware inventory.

        :param VendorProvidedBundle:    Boolean value indicating if the vendor is required to provide a corrupt bundle.
                                        True by default.

        :returns:		                SoftwareID of the component to be corrupted (in hex format)
        :rtype:                         str. None in case of failure
        """
        MyName = __name__ + "." + self.ctam_get_component_to_be_corrupted.__qualname__
        vendor_provided_corrupt_pkg = self.dut().package_config.get("GPU_FW_IMAGE_CORRUPT_COMPONENT", {}).get("Package", "")
        if VendorProvidedBundle and vendor_provided_corrupt_pkg == "":
            msg = "Missing corrupt bundle name in package info file."
            self.test_run().add_log(LogSeverity.ERROR, msg)
            corrupt_component_id = None

        else:
            corrupt_component_id = self.dut().package_config.get("GPU_FW_IMAGE_CORRUPT_COMPONENT", {}).get("CorruptComponentIdentifier", "")
            if corrupt_component_id == "":
                if VendorProvidedBundle:
                    msg = "CorruptComponentIdentifier must be provided for bundle {package_name}."
                    self.test_run().add_log(LogSeverity.ERROR, msg)
                    corrupt_component_id = None
                else:
                    JSONData = self.ctam_getfi(expanded=1)
                    for element in JSONData["Members"]:
                        if str(element["Updateable"]) == "True":
                            corrupt_component_id = element["SoftwareId"]
            msg = f"{MyName} returned component ID to be corrupted: {corrupt_component_id}"
            self.test_run().add_log(LogSeverity.DEBUG, msg)
        return corrupt_component_id


    def get_JSONFWFilePayload_file(self, image_type="default", corrupted_component_id=None):
        """
        :Description:           Get Payload file

        :param expanded:		image type

        :returns:	            File path
        :rtype:                 string
        """

        # FIXME: Refactor.. Lots of repeated code
        # if not self.dut().package_config:
        #     raise Exception("Please provide data in package config file to run this test case...")
        has_signature = self.dut().package_config.get("GPU_FW_IMAGE", {}).get("HasSignature", "")
        singature_struct_bytes = self.dut().package_config.get("GPU_FW_IMAGE", {}).get("SignatureStructBytes", "")
        package_config = self.dut().package_config
        cwd = self.dut().cwd
        if image_type == "default":
            return os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
            )
        elif image_type == "large":
            if package_config.get("GPU_FW_IMAGE_LARGE", {}).get("Package", "") != "":
                return os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE_LARGE", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE_LARGE", {}).get("Package", ""),
                )
            else:
                golden_fwpkg_path = os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
                )
                JSONData = self.ctam_getus()
                max_bundle_size = JSONData.get("MaxImageSizeBytes") # FIXME: Do we need a default?
                return PLDMFwpkg.make_large_package(golden_fwpkg_path, max_bundle_size)

        elif image_type == "invalid_sign":
            if package_config.get("GPU_FW_IMAGE_INVALID_SIGNED", {}).get("Package", "") != "":
                return os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE_INVALID_SIGNED", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE_INVALID_SIGNED", {}).get("Package", ""),
                )
            else:
                golden_fwpkg_path = os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
                )
                return FwpkgSignature.invalidate_signature_in_pkg(golden_fwpkg_path)

        elif image_type == "invalid_pkg_uuid":
            golden_fwpkg_path = os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
            )
            return PLDMFwpkg.corrupt_package_UUID(golden_fwpkg_path)

        elif image_type == "invalid_device_uuid":
            golden_fwpkg_path = os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
            )
            return PLDMFwpkg.corrupt_device_record_uuid_in_pkg(golden_fwpkg_path,
                                                                               has_signature, singature_struct_bytes)

        elif image_type == "empty_metadata":
            if corrupted_component_id is None:
                corrupted_component_id = self.ctam_get_component_to_be_corrupted()
            msg = f"Corrupted component ID: {corrupted_component_id}"
            self.test_run().add_log(LogSeverity.DEBUG, msg)
            golden_fwpkg_path = os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
            )
            metadata_size = package_config.get("GPU_FW_IMAGE_CORRUPT_COMPONENT", {}).get("MetadataSizeBytes", 4096)
            return PLDMFwpkg.clear_component_metadata_in_pkg(golden_fwpkg_path, corrupted_component_id, metadata_size)

        elif image_type == "corrupt_component":
            if package_config.get("GPU_FW_IMAGE_CORRUPT_COMPONENT", {}).get("Package", "") != "":
                return os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE_CORRUPT_COMPONENT", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE_CORRUPT_COMPONENT", {}).get("Package", ""),
                )
            else:
                if corrupted_component_id is None:
                    corrupted_component_id = self.ctam_get_component_to_be_corrupted()
                msg = f"Corrupted component ID: {corrupted_component_id}"
                self.test_run().add_log(LogSeverity.DEBUG, msg)
                golden_fwpkg_path = os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
                )
                if "GPU_FW_IMAGE_CORRUPT_COMPONENT" not in package_config:
                    package_config["GPU_FW_IMAGE_CORRUPT_COMPONENT"] = {}
                package_config["GPU_FW_IMAGE_CORRUPT_COMPONENT"]["Path"] = package_config.get("GPU_FW_IMAGE", {}).get("Path", "")
                package_config["GPU_FW_IMAGE_CORRUPT_COMPONENT"]["Package"] = "corrupted-pkg.fwpkg"
                corrupt_component_path = PLDMFwpkg.clear_component_image_in_pkg(golden_fwpkg_path, corrupted_component_id)
                pldm_parser = PLDMUnpack(corrupt_component_path)
                if result := pldm_parser.parse_pldm_package():
                    pldm_parser.get_full_metadata_json()
                corrupted_package_json = json.dumps(pldm_parser.full_header,
                                         sort_keys=False,
                                         indent=4)
                # Write the corrupted package json to the file
                with open(os.path.join(cwd, package_config["GPU_FW_IMAGE_CORRUPT_COMPONENT"]["Path"], "corrupted-pkg.fwpkg.json"), "w") as f:
                    f.write(corrupted_package_json)

                return corrupt_component_path

        elif image_type == "backup":
            return os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE_BACKUP", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE_BACKUP", {}).get("Package", ""),
            )
        elif image_type == "old_version":
            return os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE_OLD", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE_OLD", {}).get("Package", ""),
            )

        elif image_type == "unsigned_component_image":
            # As of now, there is no suitable way to update the component's signature on-the-fly.
            # So vendor needs to provide a bundle with an unsigned component image
            return os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE_UNSIGNED_COMPONENT", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE_UNSIGNED_COMPONENT", {}).get("Package", ""),
            )

        elif image_type == "unsigned_bundle":
            if package_config.get("GPU_FW_IMAGE_UNSIGNED_BUNDLE", {}).get("Package", "") != "":
                return os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE_UNSIGNED_BUNDLE", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE_UNSIGNED_BUNDLE", {}).get("Package", ""),
                )
            else:
                golden_fwpkg_path = os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
                )
                return FwpkgSignature.clear_signature_in_pkg(golden_fwpkg_path)

        elif image_type == "corrupt":
            if package_config.get("GPU_FW_IMAGE_CORRUPT", {}).get("Package", "") != "":
                return os.path.join(
                cwd,
                package_config.get("GPU_FW_IMAGE_CORRUPT", {}).get("Path", ""),
                package_config.get("GPU_FW_IMAGE_CORRUPT", {}).get("Package", ""),
                )
            else:
                corrupted_component_id = self.ctam_get_component_to_be_corrupted() if corrupted_component_id is None else corrupted_component_id
                msg = f"Corrupted component ID: {corrupted_component_id}"
                self.test_run().add_log(LogSeverity.DEBUG, msg)
                golden_fwpkg_path = os.path.join(
                    cwd,
                    package_config.get("GPU_FW_IMAGE", {}).get("Path", ""),
                    package_config.get("GPU_FW_IMAGE", {}).get("Package", ""),
                )
                metadata_size = package_config.get("GPU_FW_IMAGE_CORRUPT_COMPONENT", {}).get("MetadataSizeBytes", 4096)
                return PLDMFwpkg.corrupt_component_image_in_pkg(golden_fwpkg_path, corrupted_component_id, metadata_size,
                                                                has_signature, singature_struct_bytes)

        elif image_type == "negate":
            self.test_run().add_log(LogSeverity.INFO, "Negative Test Case")
            return ""
        return ""

    def _get_pkg_cfg(self, image_type):
        """
        Retrieves the device configuration and package configuration based on the specified image type.

        This is a helper method that maps image types to their corresponding configuration keys
        and fetches the associated configuration from the device's package_config.

        Args:
            image_type (str): The type of image to fetch configuration for. Must be one of:
                - "default": Maps to GPU_FW_IMAGE
                - "backup": Maps to GPU_FW_IMAGE_BACKUP
                - "old_version": Maps to GPU_FW_IMAGE_OLD

        Returns:
            tuple: A tuple containing:
                - dut: The device under test object
                - dict: The package configuration dictionary for the specified image type,
                        or an empty dictionary if the key is not found

        @param image_type The image type identifier string
        @return tuple Containing the DUT object and its corresponding package configuration
        """
        cfg_map = {
            "default": "GPU_FW_IMAGE",
            "backup": "GPU_FW_IMAGE_BACKUP",
            "old_version": "GPU_FW_IMAGE_OLD",
        }

        key = cfg_map.get(image_type)
        dut = self.dut()

        if not key:
            return dut, {}

        return dut, dut.package_config.get(cfg_map[image_type], {})

    def get_PLDMPkgJson_file(self, image_type="default"):
        """
        :Description:           Get PLDM package file

        :param expanded:		image type

        :returns:	            File path
        :rtype:                 string
        """
        pldm_json_file = ""
        dut, cfg = self._get_pkg_cfg(image_type)

        # Normal cases
        if cfg:
            pldm_json_file = os.path.join(dut.cwd, cfg.get("Path", ""), cfg.get("JSON", ""),)

        return  pldm_json_file

    def get_fwpkg_path(self, image_type="default"):
        """
        Get full path to the fwpkg for the given image type (N/N-1).
        Used when JSON is not provided and header is extracted from bundle.
        """
        pkg_path = ""

        dut, cfg = self._get_pkg_cfg(image_type)
        package = cfg.get("Package")
        if not package:
            return ""

        return os.path.join(dut.cwd, cfg.get("Path", ""), package)

    def ctam_getfi(self, expanded=0):
        """
        :Description:               Act Get Firmware Inventory
        :param expanded:		Expand Param

        :returns:	                JSON Data after running Redfish command
        :rtype:                     JSON Dict
        """
        MyName = __name__ + "." + self.ctam_getfi.__qualname__

        if expanded == 1:
            ctam_fi_uri = self.dut().uri_builder.format_uri(
                redfish_str="{BaseURI}/UpdateService/FirmwareInventory?$expand=*($levels=1)",
                component_type="GPU",
            )
            response = self.dut().run_redfish_command(uri=ctam_fi_uri)
            data = response.dict

        else:
            ctam_fi_uri = self.dut().uri_builder.format_uri(
                redfish_str="{BaseURI}/UpdateService/FirmwareInventory",
                component_type="GPU",
            )
            response = self.dut().run_redfish_command(uri=ctam_fi_uri)
            data = response.dict
        msg = f"Command is : {ctam_fi_uri} \nThe Response is : {data}"
        self.test_run().add_log(LogSeverity.DEBUG, msg)

        return data

    def ctam_getsi(self, expanded=0):
        """
        :Description:       Get Software Inventory

        :param expanded:		Expand Param

        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """
        MyName = __name__ + "." + self.ctam_getsi.__qualname__
        if expanded == 1:
            ctam_getsi_uri = self.dut().uri_builder.format_uri(
                redfish_str="{BaseURI}/UpdateService/SoftwareInventory?$expand=*($levels=1)",
                component_type="GPU",
            )
            response = self.dut().run_redfish_command(uri=ctam_getsi_uri)
            data = response.dict

        else:
            ctam_getsi_uri = self.dut().uri_builder.format_uri(
                redfish_str="{BaseURI}/UpdateService/SoftwareInventory",
                component_type="GPU",
            )
            response = self.dut().run_redfish_command(uri=ctam_getsi_uri)
            data = response.dict
        msg = f"Command is : {ctam_getsi_uri} \nThe Response is : {data}"
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        return data

    def ctam_getts(self):
        """
        :Description:       Act Get Telemetry Service
        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """

        MyName = __name__ + "." + self.ctam_getts.__qualname__
        ctam_getts_uri = self.dut().uri_builder.format_uri(
            redfish_str="{BaseURI}/TelemetryService", component_type="GPU"
        )
        response = self.dut().run_redfish_command(uri=ctam_getts_uri)
        data = response.dict
        msg = (
            f"Command is : {ctam_getts_uri} \nThe Response for this command is : {data}"
        )
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        return data

    def ctam_getus(self):
        """
        :Description:       Get Update Service
        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """
        MyName = __name__ + "." + self.ctam_getus.__qualname__

        ctam_getus_uri = self.dut().uri_builder.format_uri(
            redfish_str="{BaseURI}/UpdateService", component_type="GPU"
        )

        response = self.dut().run_redfish_command(uri=ctam_getus_uri)
        data = response.dict
        msg = f"The Redfish Command URI is : {ctam_getus_uri} \nThe Response for this command is : {data}"
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        return data

    def get_events(self):
        ctam_getes_uri = self.dut().uri_builder.format_uri(redfish_str="{BaseURI}/EventService/Subscriptions", component_type="GPU")
        response = self.dut().run_redfish_command(uri=ctam_getes_uri)
        return response.dict, ctam_getes_uri

    def ctam_getes(self, path=None):
        """
        :Description:       Get Event Service and child collection items.
        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """

        MyName = __name__ + "." + self.ctam_getes.__qualname__

        if path == "Subscriptions":
            SubscriptionsList = []
            response, ctam_getes_uri = self.get_events()
            members = response["Members"]
            if not members:
                # create event if members are empty
                self.ctam_create_es(
                destination="https://172.17.0.202:8081/redfish/v1/RedfishEvents/EventReceiver/5",
                RegistryPrefixes="ResourceEvent", Context="rm_server_5", Protocol="Redfish")
                response, _ = self.get_events()
                members = response["Members"]
            for  member in members:
                memberId = member["@odata.id"].split('/')[-1].strip()
                ctam_getsid_uri = self.dut().uri_builder.format_uri(redfish_str="{BaseURI}/EventService/Subscriptions", component_type="GPU")
                ctam_getsid_uri = ctam_getsid_uri + "/" + memberId
                response = self.dut().run_redfish_command(uri=ctam_getsid_uri)
                SubscriptionsList.append(memberId)
            data = SubscriptionsList
        else:
            ctam_getes_uri = self.dut().uri_builder.format_uri(redfish_str="{BaseURI}/EventService", component_type="GPU")
            response = self.dut().run_redfish_command(uri=ctam_getes_uri)
            data = response.dict

        msg = f"The Redfish Command URI is : {ctam_getes_uri} \nThe Response for this command is : {data}"
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        return data

    def ctam_create_es(self, destination, RegistryPrefixes, Context, Protocol):
        """
        :Description:       Create a subscription
        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """
        MyName = __name__ + "." + self.ctam_create_es.__qualname__

        ctam_uri = self.dut().uri_builder.format_uri(
            redfish_str="{BaseURI}/EventService/Subscriptions", component_type="GPU"
        )

        payload = {"Destination": destination, "RegistryPrefixes": [RegistryPrefixes], "Context": Context, "Protocol": Protocol, "HttpHeaders": []}
        response = self.dut().run_redfish_command(uri=ctam_uri, mode="POST", body=payload)

        data = response.dict
        msg = f"The Redfish Command URI is : {ctam_uri} \nThe Response for this command is : {data}"
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        return data

    def ctam_gettsks(self):
        """
        :Description:       Get Task Service
        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """
        MyName = __name__ + "." + self.ctam_getus.__qualname__

        ctam_gettsks_uri = self.dut().uri_builder.format_uri(
            redfish_str="{BaseURI}/TaskService", component_type="GPU"
        )

        response = self.dut().run_redfish_command(uri=ctam_gettsks_uri)
        data = response.dict
        msg = f"The Redfish Command URI is : {ctam_gettsks_uri} \nThe Response for this command is : {data}"
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        return data

    def _restart_ssh_tunnel_if_inactive(self):
        """
        :Description:   Restart the SSH tunnel if one is configured and no longer active.
                        With SSHTunnel: false (DUT reached directly) there is no tunnel object,
                        and an sshpass-based tunnel is only a flag with no restart support, so in
                        both cases there is nothing to restart.

        :returns:       True if a tunnel was restarted, False otherwise
        :rtype:         bool
        """
        tunnel = getattr(getattr(self.dut(), "ssh_tunnel", None), "ssh_tunnel", None)
        if not hasattr(tunnel, "is_active") or not hasattr(tunnel, "restart"):
            return False
        if not tunnel.is_active:
            tunnel.restart()
            return True
        return False

    def NodeACReset(self):
        """
        :Description:       It will Reset the node.

        :returns:           (status, power_on_start_time): status is True if the power cycle succeeds,
                            False otherwise. power_on_start_time is the time.time() value taken just
                            before the command that restores power (the single-shot power cycle command,
                            or PowerOnCommand), or None on failure. Activation is timed from this point,
                            so the power-off command and PowerOffWaitTime are not counted.
        :rtype:             Tuple[bool, float | None]
        """
        MyName = __name__ + "." + self.NodeACReset.__qualname__
        power_on_start_time = None
        single_shot_power_cycle = self.dut().dut_config.get("SingleShotPowerCycle", {}).get("value", "")
        single_shot_power_cycle_triggered = False
        if single_shot_power_cycle:
            single_shot_power_command = self.dut().dut_config.get("SingleShotPowerCycleCommand", {}).get("value", "")
            # Fetch SingleShotPowerCycleTimeOut duration from dut_config and set default value to 30 seconds
            time_out = self.dut().dut_config.get("SingleShotPowerCycleTimeOut", {}).get("value", 30)
            if not single_shot_power_command:
                self.test_run().add_log(LogSeverity.INFO, "Please provide single command for power off and power on in dut config!")
                return False, None
            # execute single shot power cycle
            self.test_run().add_log(LogSeverity.INFO, json.dumps(single_shot_power_command, indent=4))
            arguments = shlex.split(single_shot_power_command)
            cwd_path = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
            cwd_path = None if cwd_path == "/tmp" else cwd_path

            # The single command powers off and on, so the reset starts while it runs.
            power_on_start_time = time.time()
            try:
                subprocess.check_output(arguments, cwd=cwd_path,timeout=time_out, stderr=subprocess.STDOUT)
            except subprocess.TimeoutExpired:
                self.test_run().add_log(LogSeverity.INFO, "Command timed out (device likely rebooting)")
                single_shot_power_cycle_triggered = True
            except subprocess.CalledProcessError as e:
                if e.returncode in (1, 255):
                    single_shot_power_cycle_triggered = True
                    self.test_run().add_log(LogSeverity.INFO, "Power cycle triggered (connection reset expected)")
                else:
                    self.test_run().add_log(LogSeverity.ERROR, f"Power cycle failed with return code {e.returncode}: {e.output}")
                    return False, None

            except Exception as e:
                self.test_run().add_log(LogSeverity.ERROR, f"Unexpected error during power cycle | "
                                        f"Exception: {type(e).__name__} | "
                                        f"Message: {e}")
                return False, None

            time.sleep(self.dut().dut_config.get("PowerOnWaitTime", {}).get("value", 300))
            self.test_run().add_log(LogSeverity.INFO, "Power ON wait time done")
            # The channel connection may be inactive since the power cycle was initiated by logging into the DUT.
            if single_shot_power_cycle_triggered:
                self._restart_ssh_tunnel_if_inactive()
        else:
            power_off_command = self.dut().dut_config.get("PowerOffCommand", {}).get("value", "")
            power_on_command = self.dut().dut_config.get("PowerOnCommand", {}).get("value", "")
            if not power_off_command or not power_on_command:
                self.test_run().add_log(LogSeverity.INFO, "Please provide both power on and power off command in dut config!")
                return False, None
            # execute power off
            self.test_run().add_log(LogSeverity.INFO, json.dumps(power_off_command, indent=4))
            arguments = shlex.split(power_off_command)
            cwd_path = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
            cwd_path = None if cwd_path == "/tmp" else cwd_path
            subprocess.check_output(arguments, cwd=cwd_path)
            time.sleep(self.dut().dut_config.get("PowerOffWaitTime", {}).get("value", 60))
            self.test_run().add_log(LogSeverity.INFO, "Power Off wait time done")
            # execute power on
            self.test_run().add_log(LogSeverity.INFO, json.dumps(power_on_command, indent=4))
            arguments = shlex.split(power_on_command)
            power_on_start_time = time.time()
            subprocess.check_output(arguments, cwd=cwd_path)
            time.sleep(self.dut().dut_config.get("PowerOnWaitTime", {}).get("value", 300))
            self.test_run().add_log(LogSeverity.INFO, "Power ON wait time done")
        return True, power_on_start_time

    def IsGPUReachable(self):
        """
        :Description:        It will check for GPU is available or not using Redfish command

        :returns:	         JSON data after executing redfish command
        :rtype:              JSON Dict
        """
        MyName = __name__ + "." + self.IsGPUReachable.__qualname__
        ctam_getus_uri = self.dut().uri_builder.format_uri(
            redfish_str="{BaseURI}{GPUCheckURI}", component_type="GPU"
        )
        FwActivationTimeMax = self.dut().dut_config["FwActivationTimeMax"]["value"] 
        threshold = 2 * FwActivationTimeMax
        try: 
            start_time = time.time()
            response = self.dut().run_redfish_command(uri=ctam_getus_uri)
            while response == None:
                if (time.time() - start_time > threshold):
                    msg = f"GPU has reached max wait time: {threshold} secs"
                    self.test_run().add_log(LogSeverity.ERROR, msg)
                    return {}
                time.sleep(5)
                response = self.dut().run_redfish_command(uri=ctam_getus_uri) # wait until redfish endpoint is reachable
            connection_establish_time = time.time() - start_time    
            self.test_run().add_log(
                LogSeverity.INFO, f"GPU connection established in {connection_establish_time:.3f} secs"
                )         
            if hasattr(response, "getheader"):
                resp_header = response.getheader(name="Content-Type")
                if resp_header:
                    JSONData = response.dict
                else:
                    JSONData = response.text
                msg = "GPU Reachable info : {}".format(JSONData)
                self.test_run().add_log(LogSeverity.INFO, msg)
                return JSONData
            return {}
        except Exception as e:
            msg = f"Exception Raised: {str(e)}"
            self.test_run().add_log(LogSeverity.ERROR, msg)
            return {} 
			  
    def ctam_activate_time_check(self, activation_time, fwupd_hyst_wait=True):
        FwActivationTimeMax = self.dut().dut_config["FwActivationTimeMax"]["value"]
        failure_reason = ""
        if (activation_time) > FwActivationTimeMax:
            ActivationStatus = False
            msg = f"activation time = {activation_time}, Expected <= {FwActivationTimeMax} seconds."
            self.test_run().add_log(LogSeverity.WARNING, msg)
            failure_reason = msg
        else:
            ActivationStatus = True

        if fwupd_hyst_wait:
            IdleWaitTime = self.dut().dut_config["IdleWaitTimeAfterFirmwareUpdate"]["value"]
            msg = f"Execution will be delayed by {IdleWaitTime} seconds."
            self.test_run().add_log(LogSeverity.INFO, msg)
            time.sleep(IdleWaitTime)
            msg = f"Execution is delayed successfully by {IdleWaitTime} seconds."
            self.test_run().add_log(LogSeverity.INFO, msg)
            
        return ActivationStatus, failure_reason  
        

    
    def ctam_activate_ac(self, gpu_check=True, fwupd_hyst_wait=True):
        """
        :Description:					Activate AC
        
        :param check_time:              Check the activation time does not exceed maximum time per spec

        :returns:				    	ActivationStatus
        :rtype: 						Bool, string
        """
        MyName = __name__ + "." + self.ctam_activate_ac.__qualname__
        ActivationStatus = False
        failure_reason = ""
        activation_time = 0
        FwActivationTimeMax = self.dut().dut_config["FwActivationTimeMax"]["value"]

        reset_status, power_on_start_time = self.NodeACReset()
        if not reset_status:
            failure_reason = "Error while running power cycle"
            return ActivationStatus, failure_reason, activation_time 
        
        if gpu_check:
            # Activation is timed from the command that restores power, excluding power-off time.
            ActivationStartTime = power_on_start_time
            try:
                resp = self.IsGPUReachable()   # If GPU response is {} or None 
                if not resp:  
                    failure_reason = "GPU wasn't reachable after reboot"
                    return ActivationStatus, failure_reason, activation_time
            
                while "error" in resp or "Not Implemented" in resp:  # declaration pending
                    gpu_reach_time = time.time() - ActivationStartTime
                    if gpu_reach_time > (2 * FwActivationTimeMax): 
                        msg = "GPU showing error"
                        self.test_run().add_log(LogSeverity.DEBUG, msg)
                        failure_reason = msg
                        return ActivationStatus, failure_reason, activation_time
                    msg = "Waiting for GPU to be back up"
                    self.test_run().add_log(LogSeverity.DEBUG, msg)
                    time.sleep(30)
                    # recheck gpu
                    resp = self.IsGPUReachable()

                gpu_reach_time = round((time.time() - ActivationStartTime), 3) 
                print(f"Time to reach GPU: {gpu_reach_time} secs ")   

                gpu_enable_start_time = time.time()
                while (resp["Status"]["State"] != "Enabled"): # declaration pending
                    # put this in try except
                    gpu_enable_time = time.time() - ActivationStartTime
                    if gpu_enable_time > (2 * FwActivationTimeMax):
                        msg = "GPU still not up, {}".format(
                                (self.IsGPUReachable())["Status"]["State"])
                        # failure_reason = msg + f" Activation is taking longer than the maximum time specified {FwActivationTimeMax} seconds."
                        failure_reason = "GPU not up, activation delayed "
                        return ActivationStatus, failure_reason, activation_time  
                    msg = "Waiting for GPU to be back up, {}".format(
                            (self.IsGPUReachable())["Status"]["State"])
                    self.test_run().add_log(LogSeverity.DEBUG, msg)
                    time.sleep(30)
                    resp = self.IsGPUReachable()

                gpu_enable_time = round((time.time() - gpu_enable_start_time), 3)
                print(f"Time for GPU to be back up: {gpu_enable_time} secs") 

            except Exception as e:
                ActivationStatus = False
                msg = f"Exception Raised: {str(e)}"
                self.test_run().add_log(LogSeverity.ERROR, msg)
                failure_reason = msg
                return ActivationStatus, failure_reason, activation_time

            ActivationEndTime = time.time()
            activation_time = ActivationEndTime - ActivationStartTime   
            ActivationStatus = True

        if fwupd_hyst_wait == True:
            IdleWaitTime = self.dut().dut_config["IdleWaitTimeAfterFirmwareUpdate"]["value"]
            msg = f"Execution will be delayed by {IdleWaitTime} seconds."
            self.test_run().add_log(LogSeverity.INFO, msg)
            time.sleep(IdleWaitTime)
            msg = f"Execution is delayed successfully by {IdleWaitTime} seconds."
            self.test_run().add_log(LogSeverity.INFO, msg)
            
        return ActivationStatus, failure_reason, activation_time
    
    def RedfishTriggerDumpCollection(self, DiagnosticDataType, URI, OEMDiagnosticDataType=None):
        """
        :Description:                     It will trigger the collection of diagnostic data.
        :param DiagnosticDataType:		  e.g. Manager, OEM etc.
        :param URI:		                  URI for creating URL
        :param OEMDiagnosticDataType:     Type of OEM Diagnostic. default=None.

        :returns:		      JSON data after executing redfish command
        :rtype:               JSON Dict
        """
        MyName = __name__ + "." + self.RedfishTriggerDumpCollection.__qualname__
        URL = URI + "/LogServices/Dump/Actions/LogService.CollectDiagnosticData"
        msg = "Dump Collection URL = {}".format(URL)
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        
        payload = { "DiagnosticDataType": DiagnosticDataType }
        if OEMDiagnosticDataType:
            payload["OEMDiagnosticDataType"] = "DiagnosticType=" + OEMDiagnosticDataType
        response = self.dut().run_redfish_command(uri=URL, mode="POST", body=payload)
        JSONData = response.dict

        msg = "{0}: RedFish Input: {1} Result: {2}".format(MyName, payload, JSONData)
        self.test_run().add_log(LogSeverity.INFO, msg)
        
        return JSONData
    
    @staticmethod
    def _detect_archive_format(path):
        """
        :Description:   Detect archive format from magic bytes.
        :returns:       one of "xz", "gzip", "zstd", "bz2", "tar" or "unknown"
        """
        try:
            with open(path, "rb") as fd:
                head = fd.read(512)
        except OSError:
            return "unknown"
        if head.startswith(b"\xfd7zXZ\x00"):
            return "xz"
        if head.startswith(b"\x1f\x8b"):
            return "gzip"
        if head.startswith(b"\x28\xb5\x2f\xfd"):
            return "zstd"
        if head.startswith(b"BZh"):
            return "bz2"
        if head[257:262] == b"ustar":
            return "tar"
        return "unknown"

    def _handle_zstd_dump(self, dump_tarball_path, dt, check_response):
        """
        :Description:   Extract a zstd compressed dump. Needs the zstandard (or pyzstd) python
                        module; without it the archive is kept and the download is a failure.
        :returns:       Path to extracted folder, None on failure
        """
        import tarfile
        zstd_mod = None
        try:
            import zstandard as zstd_mod
        except ImportError:
            try:
                import pyzstd as zstd_mod
            except ImportError:
                zstd_mod = None
        if zstd_mod is not None:
            DumpPath = os.path.join(
                self.dut().workspace_dir, self.dut().logger_path, "{}_dump".format(dt))
            if hasattr(zstd_mod.ZstdDecompressor, "stream_reader"):
                with open(dump_tarball_path, "rb") as fd:
                    with zstd_mod.ZstdDecompressor().stream_reader(fd) as reader:
                        with tarfile.open(fileobj=reader, mode="r|") as dump:
                            dump.extractall(DumpPath)
            else:
                with zstd_mod.open(dump_tarball_path, "rb") as zf:
                    with tarfile.open(fileobj=zf, mode="r|") as dump:
                        dump.extractall(DumpPath)
            os.remove(dump_tarball_path)
            folder_size = sum(os.path.getsize(os.path.join(dp, f)) for dp, dn, fn in os.walk(DumpPath) for f in fn)
            if folder_size > 0:
                return DumpPath
            print("Downloaded folder size is 0 KB.")
            return None
        # No zstd module installed: the content cannot be checked, so this is a failure.
        # Keep the archive under its real extension for manual inspection.
        if dump_tarball_path.endswith(".tar.xz"):
            zst_path = dump_tarball_path[:-len(".tar.xz")] + ".tar.zst"
            os.replace(dump_tarball_path, zst_path)
            dump_tarball_path = zst_path
        self.test_run().add_log(
            LogSeverity.ERROR,
            "Dump is zstd compressed and cannot be unpacked: install the 'zstandard' python module "
            "(pip install -r pip-requirements.txt). Archive kept at {}.".format(dump_tarball_path))
        return None

    def RedfishDownloadDump(self, DumpURI):
        """
        :Description:              It will download the specified dump using redfish command and untar the downloaded dump.
        :param DumpLocation:	   Dump location URI 

        :returns:				   DumpPath (Path to downloaded dump)
        :rtype:                    string
        """
        MyName = __name__ + "." + self.RedfishDownloadDump.__qualname__
        check_response = self.dut().run_redfish_command(uri=DumpURI)
        if check_response.status in range(200, 202):
            URL = DumpURI + "/attachment"
            msg = "Dump Entry URL = {}".format(URL)
            self.test_run().add_log(LogSeverity.DEBUG, msg)

            dt = datetime.now().strftime("%m_%d_%Y_%H_%M_%S")
            dump_tarball_path = os.path.join(
                    self.dut().workspace_dir,self.dut().logger_path,
                    "{}_dump.tar.xz".format(dt))

            response =  self.dut().run_redfish_command(uri=URL)
            try:
                with open(dump_tarball_path, 'wb') as fd:
                    fd.write(response.read)
                # Unzip the .tar file
                import tarfile
                archive_format = self._detect_archive_format(dump_tarball_path)
                if archive_format == "zstd":
                    return self._handle_zstd_dump(dump_tarball_path, dt, check_response)
                # xz/gzip/bz2/plain tar are auto-detected by tarfile (xz behaviour unchanged)
                dump = tarfile.open(dump_tarball_path)
                DumpPath = os.path.join(
                    self.dut().workspace_dir,self.dut().logger_path,
                    "{}_dump".format(dt))
                dump.extractall(DumpPath) # This will create a directory if it's not present already.
                dump.close()
                os.remove(dump_tarball_path) # Delete the tarball as it's not needed anymore
                folder_size = sum(os.path.getsize(os.path.join(dirpath, filename)) for dirpath, dirnames, filenames in os.walk(DumpPath) for filename in filenames)
                if folder_size > 0:
                    return DumpPath
                else:
                    print("Downloaded folder size is 0 KB.")
                    return None
            except Exception as e:
                print(str(e))
                return None
        else:
            self.test_run().add_log(LogSeverity.FATAL, "No entries found: {}".format(check_response.dict))
            return None

    def ctam_monitor_task(self, TaskID=""):
        """
        :Description:       CTAM Monitor a Task
        :param TaskID       Task ID of TaskService/Tasks (for accelerator management) to monitor
        :returns:	        (Task_Completed, JSONData response)
        :rtype:             Tuple
        """
        Task_Completed = False
        JSONData = {}
        if not TaskID:
            # need to implement the flow for no task uri
            self.test_run().add_log(LogSeverity.DEBUG,
                    "No Task ID provided."
                )
            return Task_Completed, JSONData
        TaskURI = self.dut().uri_builder.format_uri(
            redfish_str="{BaseURI}{TaskServiceURI}" + "{}".format(TaskID), component_type="GPU"
        )
        if self.dut().is_debug_mode():
            self.test_run().add_log(LogSeverity.DEBUG, f"Task URI: {TaskURI}")

        response = self.dut().run_redfish_command(TaskURI)
        JSONData = response.dict
        while JSONData["TaskState"] == "Running":
            response = self.dut().run_redfish_command(TaskURI)
            JSONData = response.dict
            if self.dut().is_debug_mode():
                self.test_run().add_log(LogSeverity.DEBUG,
                    "Task Percentage_Completion = {}".format(JSONData["PercentComplete"])
                )
            time.sleep(30)
        if JSONData["TaskState"] == "Completed" and JSONData["TaskStatus"] == "OK":
            Task_Completed = True
        else:
            Task_Completed = False

        return Task_Completed, JSONData


    def check_all_staging_tasks(self):
        task_service_uri = self.dut().uri_builder.format_uri(
            redfish_str="{BaseURI}{TaskServiceURI}", component_type="GPU"
        )
        response = self.dut().run_redfish_command(uri=task_service_uri)
        json_data = response.dict
        task_list = [i["@odata.id"] for i in json_data["Members"]]
        for task in task_list:
            self.ctam_monitor_task(TaskID=task)



    def ctam_redfish_uri_deep_hunt(self, URI, uri_hunt="", uri_listing=[], uri_analyzed=[],action=0):
        """
        :Description:			CTAM Redfish URI Deep Hunt - a recursive function to look deep till we find all instances URI
        :param URI:             The top uri under which we are searching for the uri instances (type string)
        :param uri_hunt:        URI we are hunting for (type string).
        :param uri_listing:     An array that will eventually contain a list of all URIs that house the member to hunt.
        :param uri_analyzed:    An array that will eventually contain a list of all URIs that have been searched for.
                                IMPORTANT - This filed must be passed else it will pick the list from previous test cases.
        :param action           Should be set if we are searching for action uris.

        :returns:				None
        """
        response = self.dut().run_redfish_command("{}{}".format(self.dut().uri_builder.format_uri(redfish_str="{GPUMC}", component_type="GPU"), URI))
        JSONData = response.dict
        if uri_hunt in JSONData:
            uri_listing.append(URI + "/" + uri_hunt)
            uri_analyzed.append(URI + "/" + uri_hunt)
            JSONData.pop(uri_hunt)
        if "Actions" in JSONData and (action == 1):
            self.ctam_redfish_action_hunt(JSONData["Actions"], uri_hunt,uri_listing,uri_analyzed)
            JSONData.pop("Actions")
        for element in JSONData:
            # Consider the case of nested dictionary
            if type(JSONData[element]) == type(dict()) and ("@odata.id" in JSONData[element]):
                URI = JSONData[element]["@odata.id"]
                if URI not in uri_analyzed:
                    uri_analyzed.append(URI)
                    self.ctam_redfish_uri_deep_hunt(URI, uri_hunt, uri_listing, uri_analyzed,action)
            # Consider the case of list of dictionaries
            elif type(JSONData[element]) == type([]):
                for dictionary in JSONData[element]:
                    # Verify that it is indeed an array of dictionaries
                    URI = None
                    if type(dictionary) == type(dict()) and ("@odata.id" in dictionary):
                        URI = dictionary["@odata.id"]

                    if URI and URI not in uri_analyzed:
                        uri_analyzed.append(URI)
                        self.ctam_redfish_uri_deep_hunt(URI, uri_hunt, uri_listing, uri_analyzed,action)

    def ctam_redfish_uri_hunt(self, URI, uri_hunt="", uri_listing=[]):
        """
        :Description:			CTAM Redfish URI Hunt - a recursive function to look into Members till we find all instances URI
        :param URI:             The top uri under which we are searching for the uri instances (type string)
        :param uri_hunt:        URI we are hunting for (type string).
        :param uri_listing:     An array that will eventually contain a list of all URIs that house the member to hunt.

        :returns:				None
        """
        response = self.dut().run_redfish_command(uri="{}{}".format(self.dut().uri_builder.format_uri(redfish_str="{GPUMC}", component_type="GPU"), URI))
        JSONData = response.dict
        if uri_hunt in JSONData:
            uri_listing.append(URI + "/" + uri_hunt)
            return
        elif "Id" in JSONData and (uri_hunt in JSONData["Id"]):
            # possible for member to not have a name, like EventLog
            uri_listing.append(URI)
        elif "Members" in JSONData:
            i = 0
            for element in JSONData["Members"]:
                if "@odata.id" in element:
                    URI = JSONData["Members"][i]["@odata.id"]
                    self.ctam_redfish_uri_hunt(URI, uri_hunt, uri_listing)
                    i = i + 1

    def ctam_redfish_action_hunt(self, ActionJson, target_action_hunt="", uri_listing=[],uri_analyzed=[]):
        """
        :Description:			CTAM Redfish Action Hunt - a recursive function to look deep till we find all instances that contain a "target" or "actioninfo" whose value has target_action_hunt
        :param ActionJson:              Actions JSON Dict object to work on
        :param target_action_hunt:      URI we are hunting for (type string).
        :param uri_listing:             An array that will eventually contain a list of all URIs that house the member to hunt.
        :param uri_analyzed:            An array that contains the list of uris which are already analyzed.
        :returns:				        None
        """

        if "target" in ActionJson and target_action_hunt in ActionJson["target"] and ActionJson["target"] not in uri_analyzed:
            uri_listing.append(ActionJson["target"])
            uri_analyzed.append(ActionJson["target"])
            ActionJson.pop("target")
        if "@Redfish.ActionInfo" in ActionJson and target_action_hunt in ActionJson["@Redfish.ActionInfo"] and ActionJson["@Redfish.ActionInfo"] not in uri_analyzed:
            uri_listing.append(ActionJson["@Redfish.ActionInfo"])
            uri_analyzed.append(ActionJson["@Redfish.ActionInfo"])
            ActionJson.pop("@Redfish.ActionInfo")
        for element in ActionJson:
            # Consider the case of nested dictionary
            if type(ActionJson[element]) == type(dict()):
                    self.ctam_redfish_action_hunt(ActionJson[element], target_action_hunt, uri_listing, uri_analyzed)

    def write_test_info(self, message):
        """
        :Description:           JSON Formatter for CTAM TestInfo File Logging

        :param message:		    MEssage to be added

        :returns:	            None
        """
        msg = {
                "TimeStamp": datetime.now().strftime("%m-%d-%YT%H:%M:%S"),
                "TestName": self.dut().current_test_name,
                "Message": message,
            }
        self.dut().test_info_logger.write(json.dumps(msg))

    def ctam_verify_expanded(self, JSONData):
        """
        :Description:					Check if the Redfish API response is expanded correctly (level 1)

        :param JSONData:                Redfish response in json/dictionary format
        :type JSONData:                 dictionary

        :returns:				    	result (Pass/Fail)
        :rtype: 						Bool
        """
        result = True
        for element in JSONData:
            # Simple dictionary
            if type(JSONData[element]) == type(dict()) and ("@odata.id" in JSONData[element]):
                if "@odata.type" not in JSONData[element]:
                    self.test_run().add_log(LogSeverity.ERROR, f"{JSONData[element]} is not expanded.")
                    result = False
                    break
            # List of dictionaries
            elif type(JSONData[element]) == type([]):
                for dictionary in JSONData[element]:
                    if type(dictionary) == type(dict()) and ("@odata.id" in dictionary):
                        if "@odata.type" not in dictionary:
                            self.test_run().add_log(LogSeverity.ERROR, f"{dictionary} is not expanded.")
                            result = False
                            break
        return result

    def ctam_getepc(self, expanded=1):
        """
        :Description:       Get Expanded Processor Collection

        :param expanded:		Expand Param

        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """
        # [TODO] need to figure out a way to grab all of them.
        MyName = __name__ + "." + self.ctam_getepc.__qualname__
        if expanded == 1:
            baseboard_ids = ast.literal_eval(self.dut().uri_builder.format_uri(redfish_str="{BaseboardIDs}", component_type="GPU"))
            for id in baseboard_ids:
                uri = "/Systems/" + id + "/Processors?$expand=*($levels=1)"
                ctam_getepc_uri = self.dut().uri_builder.format_uri(redfish_str="{BaseURI}" + uri, component_type="GPU")
                response = self.dut().run_redfish_command(uri=ctam_getepc_uri)
                data = response.dict

        msg = f"Command is : {ctam_getepc_uri} \nThe Response is : {data}"
        self.test_run().add_log(LogSeverity.DEBUG, msg)
        return data


    def ctam_deles(self):
        """
        :Description:       Get Event Service and child collection items.
        :returns:	        JSON Data after running Redfish command
        :rtype:             JSON Dict
        """
        # List all subscritions then grabbing one of them and delete

        MyName = __name__ + "." + self.ctam_deles.__qualname__
        ctam_getes_uri = self.dut().uri_builder.format_uri(redfish_str="{BaseURI}/EventService/Subscriptions", component_type="GPU")
        subscriptionList = self.ctam_getes("Subscriptions")
        self.test_run().add_log(LogSeverity.INFO, "subscriptionList is {}\n".format(subscriptionList))
        # FIXME: Handle when subscriptionList is empty
        if not subscriptionList:
            self.ctam_create_es(
                destination="https://172.17.0.202:8081/redfish/v1/RedfishEvents/EventReceiver/5",
                RegistryPrefixes="ResourceEvent", Context="rm_server_5", Protocol="Redfish")
            subscriptionList = self.ctam_getes("Subscriptions")
        ctam_getes_uri = ctam_getes_uri + "/" + subscriptionList[-1]
        response = self.dut().run_redfish_command(uri=ctam_getes_uri, mode="DELETE")
        status = response.status
        if (status == 200 or status == 201):
            self.test_run().add_log(LogSeverity.INFO, "Test JSON")
            self.test_run().add_log(LogSeverity.INFO, "Chassis with ID Pass: {} : {}".format(ctam_getes_uri, status))
            result = True
        else:
            self.test_run().add_log(LogSeverity.INFO, "Chassis with ID Pass: {} : {}".format(ctam_getes_uri, status))
            result = False
        return result

    def ctam_redfish_GET_status_ok(self, uri):
        """
        :Description:   Check if the Redfish API response status is OK

        :param uri:     Redfish uri
        :type uri:      str

        :returns:       result (Pass/Fail)
        :rtype:         bool
        """
        result = True
        response = self.dut().run_redfish_command(uri=uri)
        JSONData = response.dict
        status = response.status
        if status == 200 or status == 201:
            self.test_run().add_log(LogSeverity.INFO, "GET request Passed: {} : {}".format(uri, JSONData))
        else:
            self.test_run().add_log(LogSeverity.FATAL, "GET request Failed: {} : {}".format(uri, JSONData))
            result = False
        return result

    def ctam_verify_components_health(self):
        """
        :Description:       Get Firmware Inventory details and check health of all components.
        :returns:	        bool, List of health issue components
        """

        fi_data = self.ctam_getfi(expanded=1)

        failed_devices = [member.get("Id") for member in fi_data.get("Members", [])
                     if member.get("Status", {}).get("Health") != "OK" or
                     member.get("Status", {}).get("State") != "Enabled"]
        if failed_devices:
            return False , failed_devices
        return True, []
    
    def flatten_validator_output(self, testId, testName, logger_path):
        """
        Moves RedfishInteropValidator_<timestamp> output files to parent folder
        and removes the extra directory to prevent long path issues.
        """
        subdirs = glob.glob(os.path.join(logger_path, "RedfishInteropValidator_*"))
        dest_path = os.path.join(logger_path, f"{testId}_{testName}")
        os.makedirs(dest_path, exist_ok=True)

        for subdir in subdirs:
            for item in os.listdir(subdir):
                src = os.path.join(subdir, item)
                dst = os.path.join(dest_path, item)
                try:
                    shutil.move(src, dst)
                except Exception as e:
                    print(f"Warning: Could not move src to dst: Reason: {e}")

            # Only remove after all files moved
            shutil.rmtree(subdir, ignore_errors=True)
