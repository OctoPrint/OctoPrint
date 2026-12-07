import copy
import os
import shutil
import tempfile
import unittest
from unittest import mock

# importing the file manager first avoids a circular import between
# octoprint.printer and octoprint.filemanager.storage
import octoprint.filemanager  # noqa: F401
from octoprint.printer.profile import (
    PrinterProfileManager,
    merge_connection_settings,
    profile_connection_settings,
    profile_temperature_settings,
)
from octoprint.util import yaml


class ProfileConnectionSettingsTest(unittest.TestCase):
    def test_unset(self):
        self.assertEqual(profile_connection_settings({}), (None, {}))
        self.assertEqual(profile_connection_settings(None), (None, {}))
        self.assertEqual(profile_connection_settings({"connection": None}), (None, {}))
        self.assertEqual(
            profile_connection_settings({"connection": {"connector": " "}}), (None, {})
        )

    def test_values(self):
        profile = {
            "connection": {
                "connector": " serial ",
                "parameters": {
                    "port": " usb:1A86:7523 ",
                    "baudrate": 115200,
                    "unset": None,
                },
            }
        }
        self.assertEqual(
            profile_connection_settings(profile),
            ("serial", {"port": "usb:1A86:7523", "baudrate": 115200}),
        )

    def test_merge_profile_only(self):
        profile = {
            "connection": {
                "connector": "serial",
                "parameters": {"port": "usb:1A86:7523", "baudrate": 250000},
            }
        }
        self.assertEqual(
            merge_connection_settings(profile),
            ("serial", {"port": "usb:1A86:7523", "baudrate": 250000}),
        )

    def test_merge_explicit_wins(self):
        profile = {
            "connection": {
                "connector": "serial",
                "parameters": {"port": "usb:1A86:7523", "baudrate": 250000},
            }
        }
        connector, parameters = merge_connection_settings(
            profile, connector="other", parameters={"port": "AUTO"}
        )
        # explicit values win, even an explicit AUTO, unset ones come from the profile
        self.assertEqual(connector, "other")
        self.assertEqual(parameters, {"port": "AUTO", "baudrate": 250000})

    def test_merge_none_is_unset(self):
        profile = {
            "connection": {
                "connector": None,
                "parameters": {"port": "usb:1A86:7523", "baudrate": None},
            }
        }
        connector, parameters = merge_connection_settings(
            profile, connector="serial", parameters={"port": None, "baudrate": 0}
        )
        self.assertEqual(connector, "serial")
        self.assertEqual(parameters, {"port": "usb:1A86:7523", "baudrate": 0})

    def test_merge_does_not_mutate_parameters(self):
        profile = {"connection": {"parameters": {"baudrate": 115200}}}
        parameters = {"port": "AUTO"}
        merge_connection_settings(profile, parameters=parameters)
        self.assertEqual(parameters, {"port": "AUTO"})

    def test_temperature_settings(self):
        self.assertEqual(
            profile_temperature_settings({}), {"profiles": [], "offsets": {}}
        )
        profile = {
            "temperature": {
                "profiles": [{"name": "PETG", "extruder": 240, "bed": 80, "chamber": 0}],
                "offsets": {"tool0": -2, "bed": 3, "chamber": None},
            }
        }
        self.assertEqual(
            profile_temperature_settings(profile),
            {
                "profiles": [{"name": "PETG", "extruder": 240, "bed": 80, "chamber": 0}],
                "offsets": {"tool0": -2, "bed": 3, "chamber": None},
            },
        )


class PrinterProfileManagerTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.settings_patcher = mock.patch("octoprint.printer.profile.settings")
        patched_settings = self.settings_patcher.start()
        settings = patched_settings.return_value
        settings.getBaseFolder.return_value = self.folder
        settings.checkBaseFolder.return_value = True
        settings.get.return_value = None

        self.manager = PrinterProfileManager()
        self.addCleanup(self.settings_patcher.stop)
        self.addCleanup(shutil.rmtree, self.folder, True)

    def _profile(self, identifier="test", name="Test"):
        profile = copy.deepcopy(PrinterProfileManager.default)
        profile["id"] = identifier
        profile["name"] = name
        return profile

    def test_default_has_new_blocks(self):
        profile = self.manager.get_default()
        self.assertEqual(
            profile["connection"],
            {"connector": None, "parameters": {"port": None, "baudrate": None}},
        )
        self.assertEqual(
            profile["temperature"],
            {
                "profiles": [],
                "offsets": {"tool0": None, "bed": None, "chamber": None},
            },
        )

    def test_roundtrip(self):
        profile = self._profile("roundtrip", "Roundtrip")
        profile["connection"] = {
            "connector": "serial",
            "parameters": {"port": "usb:1A86:7523:1420", "baudrate": 250000},
        }
        profile["temperature"] = {
            "profiles": [
                {"name": "PETG", "extruder": 240, "bed": 80, "chamber": 0},
                {"name": "PLA", "extruder": 210, "bed": 60},
            ],
            "offsets": {"tool0": -2, "bed": 3, "chamber": None},
        }

        self.manager.save(profile)

        loaded = self.manager.get("roundtrip")
        self.assertEqual(
            loaded["connection"],
            {
                "connector": "serial",
                "parameters": {"port": "usb:1A86:7523:1420", "baudrate": 250000},
            },
        )
        self.assertEqual(
            loaded["temperature"]["profiles"],
            [
                {"name": "PETG", "extruder": 240, "bed": 80, "chamber": 0},
                {"name": "PLA", "extruder": 210, "bed": 60, "chamber": 0},
            ],
        )
        self.assertEqual(
            loaded["temperature"]["offsets"],
            {"tool0": -2, "bed": 3, "chamber": None},
        )

    def test_legacy_profile_is_migrated(self):
        legacy = self._profile("legacy", "Legacy")
        del legacy["connection"]
        del legacy["temperature"]

        path = os.path.join(self.folder, "legacy.profile")
        with open(path, "w") as f:
            yaml.save_to_file(legacy, file=f, pretty=True)

        loaded = self.manager.get("legacy")
        self.assertEqual(
            loaded["connection"],
            {"connector": None, "parameters": {"port": None, "baudrate": None}},
        )
        self.assertEqual(
            loaded["temperature"],
            {
                "profiles": [],
                "offsets": {"tool0": None, "bed": None, "chamber": None},
            },
        )

        # migration is persisted, so it only happens once
        with open(path) as f:
            migrated = yaml.load_from_file(file=f)
        self.assertIn("connection", migrated)
        self.assertIn("temperature", migrated)

        # and a second load doesn't rewrite anything
        mtime = os.stat(path).st_mtime
        self.manager.get("legacy")
        self.assertEqual(os.stat(path).st_mtime, mtime)

    def test_invalid_values_are_dropped(self):
        profile = self._profile("invalid", "Invalid")
        profile["connection"]["parameters"] = {
            "port": 42,
            "baudrate": "not a baudrate",
        }
        profile["temperature"]["offsets"] = {
            "tool0": "2.5",
            "bed": "not a number",
            "chamber": -4,
            "tool1": 5,
        }

        saved = self.manager.save(profile)
        self.assertEqual(
            saved["connection"]["parameters"], {"port": None, "baudrate": None}
        )
        self.assertEqual(
            saved["temperature"]["offsets"],
            {"tool0": 2.5, "bed": None, "chamber": -4},
        )

    def test_string_baudrate_is_converted(self):
        profile = self._profile("baudrate", "Baudrate")
        profile["connection"]["parameters"]["baudrate"] = "115200"

        saved = self.manager.save(profile)
        self.assertEqual(saved["connection"]["parameters"]["baudrate"], 115200)

    def test_invalid_preset_is_dropped(self):
        profile = self._profile("presets", "Presets")
        profile["temperature"]["profiles"] = [
            {"name": "", "extruder": 210},
            "nonsense",
            {"extruder": 210},
            {"name": "PLA", "extruder": "210", "bed": 60},
        ]

        saved = self.manager.save(profile)
        self.assertEqual(
            saved["temperature"]["profiles"],
            [{"name": "PLA", "extruder": 210, "bed": 60, "chamber": 0}],
        )
