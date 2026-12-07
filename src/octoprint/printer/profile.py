"""
This module contains printer profile related code.

A printer profile is a ``dict`` of the following structure:

.. list-table::
   :widths: 15 5 30
   :header-rows: 1

   * - Name
     - Type
     - Description
   * - ``id``
     - ``string``
     - Internal id of the printer profile
   * - ``name``
     - ``string``
     - Human readable name of the printer profile
   * - ``model``
     - ``string``
     - Printer model
   * - ``color``
     - ``string``
     - Color to associate with the printer profile
   * - ``connection``
     - ``dict``
     - Optional connection settings to use this profile with. Unset values fall back to the
       global connection settings. Contains a ``connector`` and its ``parameters``.
   * - ``connection.connector``
     - ``string``
     - Id of the connector to use, e.g. ``serial``
   * - ``connection.parameters``
     - ``dict``
     - Connector specific parameters, e.g. ``port`` and ``baudrate`` for the serial
       connector. ``port`` may be a stable USB identifier of the form
       ``usb:VID:PID[:SERIAL]``.
   * - ``temperature``
     - ``dict``
     - Optional temperature settings specific to this printer.
   * - ``temperature.profiles``
     - ``list`` of ``dict``
     - Temperature presets to offer for this printer, each with a ``name`` and
       ``extruder``, ``bed`` and ``chamber`` temperatures. An empty list means the global
       presets are used.
   * - ``temperature.offsets``
     - ``dict``
     - Temperature offsets per heater (``tool0``, ``bed``, ``chamber``) applied on
       connection. Unset heaters (``None``) have no offset.
   * - ``volume``
     - ``dict``
     - Information about the print volume
   * - ``volume.width``
     - ``float``
     - Width of the print volume (X axis)
   * - ``volume.depth``
     - ``float``
     - Depth of the print volume (Y axis)
   * - ``volume.height``
     - ``float``
     - Height of the print volume (Z axis)
   * - ``volume.formFactor``
     - ``string``
     - Form factor of the print bed, either ``rectangular`` or ``circular``
   * - ``volume.origin``
     - ``string``
     - Location of gcode origin in the print volume, either ``lowerleft`` or ``center``
   * - ``volume.custom_box``
     - ``dict`` or ``False``
     - Custom boundary box overriding the default bounding box based on the provided width, depth, height and origin.
       If ``False``, the default boundary box will be used.
   * - ``volume.custom_box.x_min``
     - ``float``
     - Minimum valid X coordinate
   * - ``volume.custom_box.y_min``
     - ``float``
     - Minimum valid Y coordinate
   * - ``volume.custom_box.z_min``
     - ``float``
     - Minimum valid Z coordinate
   * - ``volume.custom_box.x_max``
     - ``float``
     - Maximum valid X coordinate
   * - ``volume.custom_box.y_max``
     - ``float``
     - Maximum valid Y coordinate
   * - ``volume.custom_box.z_max``
     - ``float``
     - Maximum valid Z coordinate
   * - ``heatedBed``
     - ``bool``
     - Whether the printer has a heated bed (``True``) or not (``False``)
   * - ``heatedChamber``
     - ``bool``
     - Whether the printer has a heated chamber (``True``) or not (``False``)
   * - ``extruder``
     - ``dict``
     - Information about the printer's extruders
   * - ``extruder.count``
     - ``int``
     - How many extruders the printer has (default 1)
   * - ``extruder.offsets``
     - ``list`` of ``tuple``
     - Extruder offsets relative to first extruder, list of (x, y) tuples, first is always (0,0)
   * - ``extruder.nozzleDiameter``
     - ``float``
     - Diameter of the printer nozzle(s)
   * - ``extruder.sharedNozzle``
     - ``boolean``
     - Whether there's only one nozzle shared among all extruders (true) or one nozzle per extruder (false).
   * - ``extruder.defaultExtrusionLength``
     - ``int``
     - Default extrusion length used in Control tab on initial page load in mm.
   * - ``axes``
     - ``dict``
     - Information about the printer axes
   * - ``axes.x``
     - ``dict``
     - Information about the printer's X axis
   * - ``axes.x.speed``
     - ``float``
     - Speed of the X axis in mm/min
   * - ``axes.x.inverted``
     - ``bool``
     - Whether a positive value change moves the nozzle away from the print bed's origin (False, default) or towards it (True)
   * - ``axes.y``
     - ``dict``
     - Information about the printer's Y axis
   * - ``axes.y.speed``
     - ``float``
     - Speed of the Y axis in mm/min
   * - ``axes.y.inverted``
     - ``bool``
     - Whether a positive value change moves the nozzle away from the print bed's origin (False, default) or towards it (True)
   * - ``axes.z``
     - ``dict``
     - Information about the printer's Z axis
   * - ``axes.z.speed``
     - ``float``
     - Speed of the Z axis in mm/min
   * - ``axes.z.inverted``
     - ``bool``
     - Whether a positive value change moves the nozzle away from the print bed (False, default) or towards it (True)
   * - ``axes.e``
     - ``dict``
     - Information about the printer's E axis
   * - ``axes.e.speed``
     - ``float``
     - Speed of the E axis in mm/min
   * - ``axes.e.inverted``
     - ``bool``
     - Whether a positive value change extrudes (False, default) or retracts (True) filament

.. autoclass:: PrinterProfileManager
   :members:

.. autoclass:: BedFormFactor
   :members:

.. autoclass:: BedOrigin
   :members:

.. autoclass:: SaveError

.. autoclass:: CouldNotOverwriteError

.. autoclass:: InvalidProfileError
"""

__author__ = "Gina Häußge <osd@foosel.net>"
__license__ = "GNU Affero General Public License http://www.gnu.org/licenses/agpl.html"
__copyright__ = "Copyright (C) 2014 The OctoPrint Project - Released under terms of the AGPLv3 License"


import copy
import logging
import os
import re

from octoprint.settings import settings, valid_boolean_trues
from octoprint.util import (
    dict_contains_keys,
    dict_merge,
    dict_sanitize,
    is_hidden_path,
    yaml,
)

_TEMPERATURE_OFFSET_KEYS = ("tool0", "bed", "chamber")
"""Heaters that can have a per profile temperature offset."""

_TEMPERATURE_OFFSET_KEY_RE = re.compile(r"^(tool0|bed|chamber)$")
"""Regex matching the supported per profile temperature offset keys."""

_TEMPERATURE_PRESET_KEYS = ("extruder", "bed", "chamber")
"""Numeric fields of a per profile temperature preset."""


class SaveError(Exception):
    """Saving a profile failed"""

    pass


class CouldNotOverwriteError(SaveError):
    """Overwriting of a profile not allowed"""

    pass


class InvalidProfileError(Exception):
    """Profile invalid"""

    pass


def profile_connection_settings(profile) -> tuple[str | None, dict]:
    """
    Returns the connection settings stored on a printer profile.

    The result is a ``(connector, parameters)`` tuple. Values that are unset on
    the profile (``None`` or an empty string) are omitted, so callers can fall
    back to the global connection settings for them.

    Profiles without connection settings, e.g. profiles written by older
    versions of OctoPrint, yield ``(None, {})``.
    """
    if not isinstance(profile, dict):
        return None, {}

    connection = profile.get("connection")
    if not isinstance(connection, dict):
        return None, {}

    connector = connection.get("connector")
    if isinstance(connector, str):
        connector = connector.strip() or None
    else:
        connector = None

    parameters = {}
    raw_parameters = connection.get("parameters")
    if isinstance(raw_parameters, dict):
        for key, value in raw_parameters.items():
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            parameters[key] = value.strip() if isinstance(value, str) else value

    return connector, parameters


def merge_connection_settings(
    profile, connector: str | None = None, parameters: dict | None = None
) -> tuple[str | None, dict]:
    """
    Merges explicitly requested connection settings with those stored on a profile.

    Explicit values always win over values from the profile, including an
    explicit ``"AUTO"``. Parameters that were not provided at all or were set
    to ``None`` are taken from the profile. This keeps the previous behaviour
    for clients and plugins that only pass the parameters they know about, while
    allowing a printer profile to carry connection defaults.

    Returns the merged ``(connector, parameters)`` tuple.
    """
    parameters = dict(parameters or {})
    profile_connector, profile_parameters = profile_connection_settings(profile)

    if connector is None:
        connector = profile_connector

    for key, value in profile_parameters.items():
        if parameters.get(key) is None:
            parameters[key] = value

    return connector, parameters


def profile_temperature_settings(profile) -> dict:
    """
    Returns the temperature settings stored on a printer profile.

    The result is a dict with a ``profiles`` list of presets (``name``,
    ``extruder``, ``bed`` and ``chamber``) and an ``offsets`` dict mapping
    heater identifiers to offsets. Heaters without a configured offset map to
    ``None``. Unset values yield empty containers.
    """
    if not isinstance(profile, dict):
        return {"profiles": [], "offsets": {}}

    temperature = profile.get("temperature")
    if not isinstance(temperature, dict):
        return {"profiles": [], "offsets": {}}

    profiles = temperature.get("profiles")
    offsets = temperature.get("offsets")
    return {
        "profiles": profiles if isinstance(profiles, list) else [],
        "offsets": offsets if isinstance(offsets, dict) else {},
    }


class BedFormFactor:
    """Valid values for bed form factor"""

    RECTANGULAR = "rectangular"
    """Rectangular bed"""

    CIRCULAR = "circular"
    """Circular bed"""

    @classmethod
    def values(cls):
        return [
            getattr(cls, name)
            for name in cls.__dict__
            if not (name.startswith("__") or name == "values")
        ]


class BedOrigin:
    """Valid values for bed origin"""

    LOWERLEFT = "lowerleft"
    """Origin at lower left corner of the bed when looking from the top"""

    CENTER = "center"
    """Origin at the center of the bed when looking from top"""

    @classmethod
    def values(cls):
        return [
            getattr(cls, name)
            for name in cls.__dict__
            if not (name.startswith("__") or name == "values")
        ]


class PrinterProfileManager:
    """
    Manager for printer profiles. Offers methods to select the globally used printer profile and to list, add, remove,
    load and save printer profiles.
    """

    default = {
        "id": "_default",
        "name": "Default",
        "model": "Generic RepRap Printer",
        "color": "default",
        "connection": {
            "connector": None,
            "parameters": {
                "port": None,
                "baudrate": None,
            },
        },
        "temperature": {
            "profiles": [],
            "offsets": {
                "tool0": None,
                "bed": None,
                "chamber": None,
            },
        },
        "volume": {
            "width": 200,
            "depth": 200,
            "height": 200,
            "formFactor": BedFormFactor.RECTANGULAR,
            "origin": BedOrigin.LOWERLEFT,
            "custom_box": False,
        },
        "heatedBed": True,
        "heatedChamber": False,
        "extruder": {
            "count": 1,
            "offsets": [(0, 0)],
            "nozzleDiameter": 0.4,
            "sharedNozzle": False,
            "defaultExtrusionLength": 5,
        },
        "axes": {
            "x": {"speed": 6000, "inverted": False},
            "y": {"speed": 6000, "inverted": False},
            "z": {"speed": 200, "inverted": False},
            "e": {"speed": 300, "inverted": False},
        },
    }

    def __init__(self):
        self._current = None
        self._logger = logging.getLogger(__name__)

        fresh = settings().checkBaseFolder("printerProfiles")
        self._folder = settings().getBaseFolder("printerProfiles")

        self._migrate_old_default_profile()
        self._verify_default_available(fresh=fresh)

    def _migrate_old_default_profile(self):
        default_overrides = settings().get(["printerProfiles", "defaultProfile"])
        if not default_overrides:
            return

        if self.exists("_default"):
            return

        if not isinstance(default_overrides, dict):
            self._logger.warning(
                "Existing default profile from settings is not a valid profile, refusing to migrate: {!r}".format(
                    default_overrides
                )
            )
            return

        default_overrides["id"] = "_default"
        self.save(default_overrides)

        settings().set(["printerProfiles", "defaultProfile"], None)
        settings().save()

        self._logger.info(
            "Migrated default printer profile from settings to _default.profile: {!r}".format(
                default_overrides
            )
        )

    def _verify_default_available(self, fresh=False):
        default_id = settings().get(["printerProfiles", "default"])
        if default_id is None:
            default_id = "_default"

        if not self.exists(default_id):
            if not self.exists("_default"):
                if not fresh:
                    if default_id == "_default":
                        self._logger.error(
                            "Profile _default does not exist, creating _default again and setting it as default"
                        )
                    else:
                        self._logger.error(
                            "Selected default profile {} and _default do not exist, creating _default again and setting it as default".format(
                                default_id
                            )
                        )
                self.save(self.__class__.default, allow_overwrite=True, make_default=True)
            else:
                self._logger.error(
                    "Selected default profile {} does not exist, resetting to _default".format(
                        default_id
                    )
                )
                settings().set(["printerProfiles", "default"], "_default")
                settings().save()
            default_id = "_default"

        profile = self.get(default_id)
        if profile is None:
            self._logger.error(
                "Selected default profile {} is invalid, resetting to default values".format(
                    default_id
                )
            )
            profile = copy.deepcopy(self.__class__.default)
            profile["id"] = default_id
            self.save(self.__class__.default, allow_overwrite=True, make_default=True)

    def select(self, identifier):
        if identifier is None or not self.exists(identifier):
            self._current = self.get_default()
            return False
        else:
            self._current = self.get(identifier)
            if self._current is None:
                self._logger.error(
                    "Profile {} is invalid, cannot select, falling back to default".format(
                        identifier
                    )
                )
                self._current = self.get_default()
                return False
            else:
                return True

    def deselect(self):
        self._current = None

    def get_all(self):
        return self._load_all()

    def get(self, identifier):
        try:
            if self.exists(identifier):
                return self._load_from_path(self._get_profile_path(identifier))
            else:
                return None
        except InvalidProfileError:
            return None

    def remove(self, identifier, trigger_event=False):
        if self._current is not None and self._current["id"] == identifier:
            return False
        elif settings().get(["printerProfiles", "default"]) == identifier:
            return False

        removed = self._remove_from_path(self._get_profile_path(identifier))
        if removed and trigger_event:
            from octoprint.events import Events, eventManager

            payload = {"identifier": identifier}
            eventManager().fire(Events.PRINTER_PROFILE_DELETED, payload=payload)

        return removed

    def save(
        self, profile, allow_overwrite=False, make_default=False, trigger_event=False
    ):
        if "id" in profile:
            identifier = profile["id"]
        elif "name" in profile:
            identifier = profile["name"]
        else:
            raise InvalidProfileError("profile must contain either id or name")

        identifier = self._sanitize(identifier)
        profile["id"] = identifier

        self._migrate_profile(profile)
        profile = dict_sanitize(profile, self.__class__.default)
        profile = dict_merge(self.__class__.default, profile)

        path = self._get_profile_path(identifier)
        is_overwrite = os.path.exists(path)

        self._save_to_path(path, profile, allow_overwrite=allow_overwrite)

        if make_default:
            settings().set(["printerProfiles", "default"], identifier)
            settings().save()

        if self._current is not None and self._current["id"] == identifier:
            self.select(identifier)

        from octoprint.events import Events, eventManager

        if trigger_event:
            payload = {"identifier": identifier}
            event = (
                Events.PRINTER_PROFILE_MODIFIED
                if is_overwrite
                else Events.PRINTER_PROFILE_ADDED
            )
            eventManager().fire(event, payload=payload)

        return self.get(identifier)

    def is_default_unmodified(self):
        default = settings().get(["printerProfiles", "default"])
        return default is None or default == "_default" or not self.exists("_default")

    @property
    def profile_count(self):
        return len(self._load_all_identifiers())

    @property
    def last_modified(self):
        dates = [os.stat(self._folder).st_mtime]
        dates += [
            entry.stat().st_mtime
            for entry in os.scandir(self._folder)
            if entry.name.endswith(".profile")
        ]
        return max(dates)

    def get_default(self):
        default = settings().get(["printerProfiles", "default"])
        if default is not None and self.exists(default):
            profile = self.get(default)
            if profile is not None:
                return profile
            else:
                self._logger.warning(
                    "Default profile {} is invalid, falling back to built-in defaults".format(
                        default
                    )
                )

        return copy.deepcopy(self.__class__.default)

    def set_default(self, identifier):
        all_identifiers = self._load_all_identifiers()
        if identifier is not None and identifier not in all_identifiers:
            return

        settings().set(["printerProfiles", "default"], identifier)
        settings().save()

    def get_current_or_default(self):
        if self._current is not None:
            return self._current
        else:
            return self.get_default()

    def get_current(self):
        return self._current

    def exists(self, identifier):
        if identifier is None:
            return False
        else:
            path = self._get_profile_path(identifier)
            return os.path.exists(path) and os.path.isfile(path)

    def _load_all(self):
        all_identifiers = self._load_all_identifiers()
        results = {}
        for identifier, path in all_identifiers.items():
            try:
                profile = self._load_from_path(path)
            except InvalidProfileError:
                self._logger.warning(f"Profile {identifier} is invalid, skipping")
                continue

            if profile is None:
                continue

            results[identifier] = dict_merge(self.__class__.default, profile)
        return results

    def _load_all_identifiers(self):
        results = {}
        for entry in os.scandir(self._folder):
            if is_hidden_path(entry.name) or not entry.name.endswith(".profile"):
                continue

            if not entry.is_file():
                continue

            identifier = entry.name[: -len(".profile")]
            results[identifier] = entry.path
        return results

    def _load_from_path(self, path):
        if not os.path.exists(path) or not os.path.isfile(path):
            return None

        profile = yaml.load_from_file(path=path)

        if profile is None or not isinstance(profile, dict):
            raise InvalidProfileError("Profile is None or not a dictionary")

        if self._migrate_profile(profile):
            try:
                self._save_to_path(path, profile, allow_overwrite=True)
            except Exception:
                self._logger.exception(
                    "Tried to save profile to {path} after migrating it while loading, ran into exception".format(
                        path=path
                    )
                )

        profile = self._ensure_valid_profile(profile)

        if not profile:
            self._logger.warning("Invalid profile: %s" % path)
            raise InvalidProfileError()
        return profile

    def _save_to_path(self, path, profile, allow_overwrite=False):
        validated_profile = self._ensure_valid_profile(profile)
        if not validated_profile:
            raise InvalidProfileError()

        if os.path.exists(path) and not allow_overwrite:
            raise SaveError(
                "Profile %s already exists and not allowed to overwrite" % profile["id"]
            )

        from octoprint.util import atomic_write

        try:
            with atomic_write(path, mode="wt", max_permissions=0o666) as f:
                yaml.save_to_file(profile, file=f, pretty=True)
        except Exception as e:
            self._logger.exception(
                "Error while trying to save profile %s" % profile["id"]
            )
            raise SaveError(
                "Cannot save profile {}: {}".format(profile["id"], str(e))
            ) from e

    def _remove_from_path(self, path):
        try:
            os.remove(path)
            return True
        except Exception:
            return False

    def _get_profile_path(self, identifier):
        return os.path.join(self._folder, "%s.profile" % identifier)

    def _sanitize(self, name):
        if name is None:
            return None

        if "/" in name or "\\" in name:
            raise ValueError("name must not contain / or \\")

        import string

        valid_chars = "-_.() {ascii}{digits}".format(
            ascii=string.ascii_letters, digits=string.digits
        )
        sanitized_name = "".join(c for c in name if c in valid_chars)
        sanitized_name = sanitized_name.replace(" ", "_")
        return sanitized_name

    def _migrate_profile(self, profile):
        # make sure profile format is up to date
        modified = False

        if (
            "volume" in profile
            and "formFactor" in profile["volume"]
            and "origin" not in profile["volume"]
        ):
            profile["volume"]["origin"] = (
                BedOrigin.CENTER
                if profile["volume"]["formFactor"] == BedFormFactor.CIRCULAR
                else BedOrigin.LOWERLEFT
            )
            modified = True

        if "volume" in profile and "custom_box" not in profile["volume"]:
            profile["volume"]["custom_box"] = False
            modified = True

        if "extruder" in profile and "sharedNozzle" not in profile["extruder"]:
            profile["extruder"]["sharedNozzle"] = False
            modified = True

        if (
            "extruder" in profile
            and "sharedNozzle" in profile["extruder"]
            and profile["extruder"]["sharedNozzle"]
        ):
            profile["extruder"]["offsets"] = [(0.0, 0.0)]
            modified = True

        if "extruder" in profile and "defaultExtrusionLength" not in profile["extruder"]:
            profile["extruder"]["defaultExtrusionLength"] = self.default["extruder"][
                "defaultExtrusionLength"
            ]
            modified = True

        if "heatedChamber" not in profile:
            profile["heatedChamber"] = False
            modified = True

        if self._migrate_connection_and_temperature(profile):
            modified = True

        return modified

    def _migrate_connection_and_temperature(self, profile):
        # make sure the optional connection and temperature blocks exist with
        # all their keys, so profiles written by older versions stay valid
        modified = False
        default = self.__class__.default

        connection = profile.get("connection")
        if not isinstance(connection, dict):
            connection = {}
            profile["connection"] = connection
            modified = True

        if "connector" not in connection:
            connection["connector"] = default["connection"]["connector"]
            modified = True

        parameters = connection.get("parameters")
        if not isinstance(parameters, dict):
            parameters = {}
            connection["parameters"] = parameters
            modified = True

        for key, value in default["connection"]["parameters"].items():
            if key not in parameters:
                parameters[key] = value
                modified = True

        temperature = profile.get("temperature")
        if not isinstance(temperature, dict):
            temperature = {}
            profile["temperature"] = temperature
            modified = True

        for key, value in default["temperature"].items():
            if key not in temperature:
                temperature[key] = copy.deepcopy(value)
                modified = True

        offsets = temperature.get("offsets")
        if not isinstance(offsets, dict):
            offsets = {}
            temperature["offsets"] = offsets
            modified = True

        for key in _TEMPERATURE_OFFSET_KEYS:
            if key not in offsets:
                offsets[key] = None
                modified = True

        return modified

    def _ensure_valid_profile(self, profile):
        # ensure all keys are present
        if not dict_contains_keys(self.default, profile):
            self._logger.warning(
                "Profile invalid, missing keys. Expected: {expected!r}. Actual: {actual!r}".format(
                    expected=list(self.default.keys()), actual=list(profile.keys())
                )
            )
            return False

        # conversion helper
        def convert_value(profile, path, converter):
            value = profile
            for part in path[:-1]:
                if not isinstance(value, dict) or part not in value:
                    raise RuntimeError("%s is not contained in profile" % ".".join(path))
                value = value[part]

            if not isinstance(value, dict) or path[-1] not in value:
                raise RuntimeError("%s is not contained in profile" % ".".join(path))

            value[path[-1]] = converter(value[path[-1]])

        def validate_value(profile, path, validator):
            value = profile
            for part in path[:-1]:
                if not isinstance(value, dict) or part not in value:
                    raise RuntimeError("%s is not contained in profile" % ".".join(path))
                value = value[part]

            if not isinstance(value, dict) or path[-1] not in value:
                raise RuntimeError("%s is not contained in profile" % ".".join(path))

            return validator(value[path[-1]])

        # convert ints
        for path in (
            ("extruder", "count"),
            ("axes", "x", "speed"),
            ("axes", "y", "speed"),
            ("axes", "z", "speed"),
            ("axes", "e", "speed"),
        ):
            try:
                convert_value(profile, path, int)
            except Exception as e:
                self._logger.warning(
                    "Profile has invalid value for path {path!r}: {msg}".format(
                        path=".".join(path), msg=str(e)
                    )
                )
                return False

        # convert floats
        for path in (
            ("volume", "width"),
            ("volume", "depth"),
            ("volume", "height"),
            ("extruder", "nozzleDiameter"),
        ):
            try:
                convert_value(profile, path, float)
            except Exception as e:
                self._logger.warning(
                    "Profile has invalid value for path {path!r}: {msg}".format(
                        path=".".join(path), msg=str(e)
                    )
                )
                return False

        # convert booleans
        for path in (
            ("axes", "x", "inverted"),
            ("axes", "y", "inverted"),
            ("axes", "z", "inverted"),
            ("axes", "e", "inverted"),
            ("extruder", "sharedNozzle"),
            ("heatedBed",),
            ("heatedChamber",),
        ):
            try:
                convert_value(profile, path, lambda v: v in valid_boolean_trues)
            except Exception as e:
                self._logger.warning(
                    "Profile has invalid value for path {path!r}: {msg}".format(
                        path=".".join(path), msg=str(e)
                    )
                )
                return False

        # validate volume size range
        for path in (
            ("volume", "width"),
            ("volume", "depth"),
            ("volume", "height"),
        ):
            if not validate_value(profile, path, lambda x: x > 0 and x < 10000):
                return False

        # validate extruder count range
        if not validate_value(
            profile, ("extruder", "count"), lambda x: x > 0 and x < 100
        ):
            return False

        # validate form factor
        if profile["volume"]["formFactor"] not in BedFormFactor.values():
            self._logger.warning(
                "Profile has invalid value volume.formFactor: {formFactor}".format(
                    formFactor=profile["volume"]["formFactor"]
                )
            )
            return False

        # validate origin type
        if profile["volume"]["origin"] not in BedOrigin.values():
            self._logger.warning(
                "Profile has invalid value in volume.origin: {origin}".format(
                    origin=profile["volume"]["origin"]
                )
            )
            return False

        # ensure origin and form factor combination is legal
        if (
            profile["volume"]["formFactor"] == BedFormFactor.CIRCULAR
            and not profile["volume"]["origin"] == BedOrigin.CENTER
        ):
            profile["volume"]["origin"] = BedOrigin.CENTER

        # force width and depth of volume to be identical for circular beds, with width being the reference
        if profile["volume"]["formFactor"] == BedFormFactor.CIRCULAR:
            profile["volume"]["depth"] = profile["volume"]["width"]

        # if we have a custom bounding box, validate it
        if profile["volume"]["custom_box"] and isinstance(
            profile["volume"]["custom_box"], dict
        ):
            if not len(profile["volume"]["custom_box"]):
                profile["volume"]["custom_box"] = False

            else:
                default_box = self._default_box_for_volume(profile["volume"])
                for prop, limiter in (
                    ("x_min", min),
                    ("y_min", min),
                    ("z_min", min),
                    ("x_max", max),
                    ("y_max", max),
                    ("z_max", max),
                ):
                    if (
                        prop not in profile["volume"]["custom_box"]
                        or profile["volume"]["custom_box"][prop] is None
                    ):
                        profile["volume"]["custom_box"][prop] = default_box[prop]
                    else:
                        value = profile["volume"]["custom_box"][prop]
                        try:
                            value = limiter(float(value), default_box[prop])
                            profile["volume"]["custom_box"][prop] = value
                        except Exception:
                            self._logger.warning(
                                "Profile has invalid value in volume.custom_box.{}: {!r}".format(
                                    prop, value
                                )
                            )
                            return False

                # make sure we actually do have a custom box and not just the same values as the
                # default box
                for prop in profile["volume"]["custom_box"]:
                    if profile["volume"]["custom_box"][prop] != default_box[prop]:
                        break
                else:
                    # exactly the same as the default box, remove custom box
                    profile["volume"]["custom_box"] = False

        # validate offsets
        offsets = []
        for offset in profile["extruder"]["offsets"]:
            if not len(offset) == 2:
                self._logger.warning(
                    "Profile has an invalid extruder.offsets entry: {entry!r}".format(
                        entry=offset
                    )
                )
                return False
            x_offset, y_offset = offset
            try:
                offsets.append((float(x_offset), float(y_offset)))
            except Exception:
                self._logger.warning(
                    "Profile has an extruder.offsets entry with non-float values: {entry!r}".format(
                        entry=offset
                    )
                )
                return False
        profile["extruder"]["offsets"] = offsets

        # normalize the optional connection and temperature settings, dropping
        # invalid values instead of rejecting the whole profile
        profile["connection"] = self._normalize_connection_settings(
            profile.get("connection")
        )
        profile["temperature"] = self._normalize_temperature_settings(
            profile.get("temperature")
        )

        return profile

    def _normalize_connection_settings(self, settings):
        if not isinstance(settings, dict):
            settings = {}

        connector = settings.get("connector")
        if isinstance(connector, str):
            connector = connector.strip() or None
        else:
            connector = None

        parameters = settings.get("parameters")
        if not isinstance(parameters, dict):
            parameters = {}

        port = parameters.get("port")
        if isinstance(port, str):
            port = port.strip() or None
        elif port is not None:
            self._logger.warning(
                "Profile has invalid value connection.parameters.port: {!r}".format(port)
            )
            port = None

        baudrate = parameters.get("baudrate")
        if baudrate is None or baudrate == "":
            baudrate = None
        else:
            try:
                baudrate = int(baudrate)
            except (TypeError, ValueError):
                self._logger.warning(
                    "Profile has invalid value connection.parameters.baudrate: {!r}".format(
                        baudrate
                    )
                )
                baudrate = None
            else:
                if baudrate <= 0:
                    self._logger.warning(
                        "Profile has invalid value connection.parameters.baudrate: {!r}".format(
                            baudrate
                        )
                    )
                    baudrate = None

        return {
            "connector": connector,
            "parameters": {"port": port, "baudrate": baudrate},
        }

    def _normalize_temperature_settings(self, settings):
        if not isinstance(settings, dict):
            settings = {}

        profiles = []
        raw_profiles = settings.get("profiles")
        if isinstance(raw_profiles, list):
            for entry in raw_profiles:
                if not isinstance(entry, dict):
                    continue

                name = entry.get("name")
                if not isinstance(name, str) or not name.strip():
                    self._logger.warning(
                        "Profile has a temperature preset without a name, ignoring it"
                    )
                    continue

                preset = {"name": name.strip()}
                for key in _TEMPERATURE_PRESET_KEYS:
                    value = entry.get(key, 0)
                    if value is None or value == "":
                        preset[key] = 0
                        continue
                    try:
                        preset[key] = int(value)
                    except (TypeError, ValueError):
                        self._logger.warning(
                            "Profile has invalid value temperature.profiles.{}.{}: {!r}".format(
                                name, key, value
                            )
                        )
                        preset[key] = 0
                profiles.append(preset)

        offsets = dict.fromkeys(_TEMPERATURE_OFFSET_KEYS)
        raw_offsets = settings.get("offsets")
        if isinstance(raw_offsets, dict):
            for key, value in raw_offsets.items():
                if not isinstance(key, str) or not _TEMPERATURE_OFFSET_KEY_RE.match(key):
                    self._logger.warning(
                        "Profile has invalid temperature offset key {!r}, ignoring it".format(
                            key
                        )
                    )
                    continue

                if value is None or value == "":
                    continue

                try:
                    value = float(value)
                except (TypeError, ValueError):
                    self._logger.warning(
                        "Profile has invalid value temperature.offsets.{}: {!r}".format(
                            key, value
                        )
                    )
                    continue

                offsets[key] = int(value) if value.is_integer() else value

        return {"profiles": profiles, "offsets": offsets}

    @staticmethod
    def _default_box_for_volume(volume):
        if volume["origin"] == BedOrigin.CENTER:
            half_width = volume["width"] / 2
            half_depth = volume["depth"] / 2
            return {
                "x_min": -half_width,
                "x_max": half_width,
                "y_min": -half_depth,
                "y_max": half_depth,
                "z_min": 0.0,
                "z_max": volume["height"],
            }
        else:
            return {
                "x_min": 0.0,
                "x_max": volume["width"],
                "y_min": 0.0,
                "y_max": volume["depth"],
                "z_min": 0.0,
                "z_max": volume["height"],
            }
