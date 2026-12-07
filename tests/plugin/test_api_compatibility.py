"""Compatibility guard for OctoPrint's plugin API.

DecaPrint is a drop-in replacement for OctoPrint, so every plugin written
against OctoPrint's public plugin API must keep working unmodified.  This
module freezes that API in ``_plugin_api_snapshot.json`` and fails as soon as
something that plugins can rely on disappears, is renamed, or gets an
incompatible signature.

The snapshot is append-only.  New API may be added, existing API may gain
optional parameters, but nothing may be removed.  Extend it with::

    python tests/plugin/test_api_compatibility.py --update

The update refuses to run when it detects a breaking change, so it can never
silently bless a removal.
"""

import argparse
import copy
import importlib
import inspect
import json
import pathlib
import re
import sys
import unittest
from unittest import mock

import octoprint.access.permissions
import octoprint.events
import octoprint.plugin
import octoprint.plugin.core
import octoprint.plugin.types

SNAPSHOT_PATH = pathlib.Path(__file__).with_name("_plugin_api_snapshot.json")
SNAPSHOT_FORMAT = 1

MODULE_NAMES = (
    "octoprint.plugin",
    "octoprint.plugin.core",
    "octoprint.plugin.types",
)

PARAM_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: "positional_only",
    inspect.Parameter.POSITIONAL_OR_KEYWORD: "positional_or_keyword",
    inspect.Parameter.VAR_POSITIONAL: "var_positional",
    inspect.Parameter.KEYWORD_ONLY: "keyword_only",
    inspect.Parameter.VAR_KEYWORD: "var_keyword",
}

POSITIONAL_KINDS = ("positional_only", "positional_or_keyword")

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_SOURCE_TEXT = None


# -- inspection helpers ----------------------------------------------------


def _repo_root():
    return _REPO_ROOT


def _source_text():
    global _SOURCE_TEXT
    if _SOURCE_TEXT is None:
        parts = []
        for path in sorted((_repo_root() / "src" / "octoprint").rglob("*.py")):
            try:
                parts.append(path.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
        _SOURCE_TEXT = "\n".join(parts)
    return _SOURCE_TEXT


def _kind(obj):
    if inspect.isclass(obj):
        return "class"
    if inspect.isfunction(obj):
        return "function"
    return "constant"


def _parameters(func):
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return None

    result = []
    for parameter in signature.parameters.values():
        if parameter.name in ("self", "cls"):
            continue
        result.append(
            {
                "name": parameter.name,
                "kind": PARAM_KINDS[parameter.kind],
                "has_default": parameter.default is not inspect.Parameter.empty,
            }
        )
    return result


def _raw_member(cls, name):
    for klass in cls.__mro__:
        if name in klass.__dict__:
            return klass.__dict__[name]
    return None


def _describe_member(cls, name):
    raw = _raw_member(cls, name)
    if isinstance(raw, property):
        return {"kind": "property"}
    if isinstance(raw, staticmethod):
        return {"kind": "staticmethod", "parameters": _parameters(raw.__func__)}
    if isinstance(raw, classmethod):
        return {"kind": "classmethod", "parameters": _parameters(raw.__func__)}
    if callable(raw):
        return {"kind": "method", "parameters": _parameters(raw)}
    return {"kind": "attribute"}


def _class_surface(cls):
    members = {}
    for name in cls.__dict__:
        if name.startswith("_") and name != "__init__":
            continue
        members[name] = _describe_member(cls, name)
    bases = sorted(base.__name__ for base in cls.__bases__ if base is not object)
    return {
        "bases": ", ".join(bases),
        "members": members,
    }


def _public_module_names(module_name):
    module = importlib.import_module(module_name)
    result = {}
    for name in sorted(dir(module)):
        if name.startswith("_"):
            continue
        obj = getattr(module, name)
        if not getattr(obj, "__module__", "").startswith("octoprint.plugin"):
            continue
        if module_name == "octoprint.plugin.core" and not inspect.isclass(obj):
            continue
        result[name] = _kind(obj)
    return result


def _surface_classes():
    classes = {}
    seen = set()
    # core and types first so classes are frozen under their defining module,
    # the octoprint.plugin aliases are covered by the module surface check
    for module_name in ("octoprint.plugin.core", "octoprint.plugin.types", *MODULE_NAMES):
        module = importlib.import_module(module_name)
        for name in _public_module_names(module_name):
            obj = getattr(module, name)
            if inspect.isclass(obj) and id(obj) not in seen:
                seen.add(id(obj))
                classes[f"{module_name}.{name}"] = obj
    return classes


def _split_bases(bases):
    return [base for base in bases.split(", ") if base]


def _documented_hooks():
    content = (_repo_root() / "docs" / "plugins" / "hooks.rst").read_text(
        encoding="utf-8"
    )
    return re.findall(r"^octoprint\.[a-z0-9_.<>]+$", content, re.MULTILINE)


def _plugin_info_attributes():
    info = octoprint.plugin.PluginInfo("compat", "compat", None)
    return sorted(name for name in vars(info) if not name.startswith("_"))


def _plugin_settings_accessors():
    settings = octoprint.plugin.PluginSettings(mock.MagicMock(), "compat")
    return sorted(set(settings.access_methods) | set(settings.deprecated_access_methods))


def _build_snapshot():
    return {
        "format": SNAPSHOT_FORMAT,
        "entry_point_group": "octoprint.plugin",
        "modules": {name: _public_module_names(name) for name in MODULE_NAMES},
        "classes": {
            path: _class_surface(cls) for path, cls in _surface_classes().items()
        },
        "functions": {
            f"octoprint.plugin.{name}": {
                "parameters": _parameters(getattr(octoprint.plugin, name))
            }
            for name in _public_module_names("octoprint.plugin")
            if inspect.isfunction(getattr(octoprint.plugin, name))
        },
        "metadata_attributes": sorted(octoprint.plugin.core.ControlProperties.all()),
        "plugin_info_attributes": _plugin_info_attributes(),
        "plugin_settings_accessors": _plugin_settings_accessors(),
        "hooks": _documented_hooks(),
        "events": {
            name: value
            for name, value in vars(octoprint.events.Events).items()
            if name.isupper() and not name.startswith("_")
        },
        "permissions": {
            key: getattr(octoprint.access.permissions.Permissions, key).key
            for key in octoprint.access.permissions.Permissions.permissions
        },
    }


def _empty_snapshot():
    return {
        "format": SNAPSHOT_FORMAT,
        "entry_point_group": "octoprint.plugin",
        "modules": {name: {} for name in MODULE_NAMES},
        "classes": {},
        "functions": {},
        "metadata_attributes": [],
        "plugin_info_attributes": [],
        "plugin_settings_accessors": [],
        "hooks": [],
        "events": {},
        "permissions": {},
    }


# -- compatibility checks --------------------------------------------------


def _check_parameters(where, expected, actual):
    if expected is None:
        return []
    if actual is None:
        return [f"{where}: signature is no longer introspectable"]

    problems = []
    actual_by_name = {parameter["name"]: parameter for parameter in actual}

    for parameter in expected:
        name = parameter["name"]
        if name not in actual_by_name:
            problems.append(f"{where}: parameter {name!r} is gone")
            continue

        found = actual_by_name[name]
        if found["kind"] != parameter["kind"]:
            problems.append(
                f"{where}: parameter {name!r} changed kind "
                f"from {parameter['kind']} to {found['kind']}"
            )
        if parameter["has_default"] and not found["has_default"]:
            problems.append(f"{where}: parameter {name!r} is no longer optional")

    expected_names = {parameter["name"] for parameter in expected}
    for parameter in actual:
        if (
            parameter["name"] not in expected_names
            and not parameter["has_default"]
            and parameter["kind"] not in ("var_positional", "var_keyword")
        ):
            problems.append(
                f"{where}: new required parameter {parameter['name']!r} was added"
            )

    expected_positional = [
        parameter["name"]
        for parameter in expected
        if parameter["kind"] in POSITIONAL_KINDS
    ]
    actual_positional = [
        parameter["name"] for parameter in actual if parameter["kind"] in POSITIONAL_KINDS
    ]
    if actual_positional[: len(expected_positional)] != expected_positional:
        problems.append(
            f"{where}: positional parameter order changed from "
            f"{expected_positional} to {actual_positional}"
        )

    return problems


def _check_snapshot(snapshot):
    problems = {
        "modules": [],
        "classes": [],
        "functions": [],
        "metadata": [],
        "plugin_info": [],
        "plugin_settings": [],
        "hooks": [],
        "events": [],
        "permissions": [],
        "entry_point": [],
    }

    for module_name, names in snapshot.get("modules", {}).items():
        try:
            current = _public_module_names(module_name)
        except Exception as exc:  # noqa: BLE001 - report, do not crash
            problems["modules"].append(f"{module_name}: cannot import: {exc}")
            continue

        for name, kind in names.items():
            if name not in current:
                problems["modules"].append(f"{module_name}.{name} is gone")
            elif current[name] != kind:
                problems["modules"].append(
                    f"{module_name}.{name} changed from {kind} to {current[name]}"
                )

    for path, expected in snapshot.get("classes", {}).items():
        module_name, _, class_name = path.rpartition(".")
        try:
            cls = getattr(importlib.import_module(module_name), class_name)
        except Exception as exc:  # noqa: BLE001 - report, do not crash
            problems["classes"].append(f"{path}: cannot import: {exc}")
            continue

        mro_names = {klass.__name__ for klass in cls.__mro__}
        for base in _split_bases(expected.get("bases", "")):
            if base not in mro_names:
                problems["classes"].append(
                    f"{path}: base class {base} is no longer part of the MRO"
                )

        for name, expected_member in expected.get("members", {}).items():
            raw = _raw_member(cls, name)
            if raw is None:
                problems["classes"].append(f"{path}.{name} is gone")
                continue

            actual_member = _describe_member(cls, name)
            if actual_member["kind"] != expected_member["kind"]:
                problems["classes"].append(
                    f"{path}.{name} changed from "
                    f"{expected_member['kind']} to {actual_member['kind']}"
                )
                continue

            problems["classes"].extend(
                _check_parameters(
                    f"{path}.{name}",
                    expected_member.get("parameters"),
                    actual_member.get("parameters"),
                )
            )

    for path, expected in snapshot.get("functions", {}).items():
        module_name, _, function_name = path.rpartition(".")
        try:
            func = getattr(importlib.import_module(module_name), function_name)
        except Exception as exc:  # noqa: BLE001 - report, do not crash
            problems["functions"].append(f"{path}: cannot import: {exc}")
            continue
        problems["functions"].extend(
            _check_parameters(path, expected.get("parameters"), _parameters(func))
        )

    control_properties = octoprint.plugin.core.ControlProperties.all()
    for name in snapshot.get("metadata_attributes", []):
        if name not in control_properties:
            problems["metadata"].append(
                f"plugin metadata attribute {name} is no longer recognized"
            )

    info = octoprint.plugin.PluginInfo("compat", "compat", None)
    for name in snapshot.get("plugin_info_attributes", []):
        if not hasattr(info, name):
            problems["plugin_info"].append(f"PluginInfo attribute {name!r} is gone")

    settings = octoprint.plugin.PluginSettings(mock.MagicMock(), "compat")
    for name in snapshot.get("plugin_settings_accessors", []):
        if not callable(getattr(settings, name, None)):
            problems["plugin_settings"].append(
                f"PluginSettings accessor {name!r} is gone"
            )

    hooks_doc = (_repo_root() / "docs" / "plugins" / "hooks.rst").read_text(
        encoding="utf-8"
    )
    core_source = _source_text()
    for hook in snapshot.get("hooks", []):
        if hook not in hooks_doc:
            problems["hooks"].append(f"hook {hook} is no longer documented")
        token = hook.replace("<phase>", "").replace("<dialog>", "").rstrip(".")
        if token not in core_source:
            problems["hooks"].append(f"hook {hook} is no longer used by the core")

    for name, value in snapshot.get("events", {}).items():
        if not hasattr(octoprint.events.Events, name):
            problems["events"].append(f"event {name} is gone")
        elif getattr(octoprint.events.Events, name) != value:
            problems["events"].append(
                f"event {name} changed from {value!r} to "
                f"{getattr(octoprint.events.Events, name)!r}"
            )

    permissions = octoprint.access.permissions.Permissions.permissions
    for name, key in snapshot.get("permissions", {}).items():
        if name not in permissions:
            problems["permissions"].append(f"permission {name} is gone")
        elif getattr(octoprint.access.permissions.Permissions, name).key != key:
            problems["permissions"].append(f"permission {name} changed its key")

    group = snapshot.get("entry_point_group")
    entry_points = (_repo_root() / "src" / "octoprint" / "__init__.py").read_text(
        encoding="utf-8"
    )
    if group and not re.search(
        rf"plugin_entry_points\s*=\s*\[\s*[\"']{re.escape(group)}[\"']", entry_points
    ):
        problems["entry_point"].append(
            f"plugin entry point group {group} is no longer used for discovery"
        )

    return problems


# -- snapshot maintenance --------------------------------------------------


def _merge_parameters(existing, current):
    if existing is None or current is None:
        return None
    merged = copy.deepcopy(existing)
    by_name = {parameter["name"]: parameter for parameter in merged}
    for parameter in current:
        if parameter["name"] in by_name:
            by_name[parameter["name"]]["has_default"] = parameter["has_default"]
        else:
            merged.append(copy.deepcopy(parameter))
    return merged


def _merge_member(existing, current):
    if "parameters" not in existing or "parameters" not in current:
        return copy.deepcopy(current)
    return {
        "kind": current["kind"],
        "parameters": _merge_parameters(existing["parameters"], current["parameters"]),
    }


def _merge_snapshot(existing, current):
    merged = copy.deepcopy(existing)
    merged["format"] = current["format"]
    merged["entry_point_group"] = current["entry_point_group"]

    for module_name, names in current["modules"].items():
        merged["modules"].setdefault(module_name, {})
        for name, kind in names.items():
            merged["modules"][module_name].setdefault(name, kind)

    for section in ("events", "permissions"):
        merged.setdefault(section, {})
        for key, value in current[section].items():
            merged[section].setdefault(key, value)

    for section in (
        "metadata_attributes",
        "plugin_info_attributes",
        "plugin_settings_accessors",
        "hooks",
    ):
        merged[section] = sorted(set(merged.get(section, [])) | set(current[section]))

    for name, spec in current["functions"].items():
        if name not in merged["functions"]:
            merged["functions"][name] = copy.deepcopy(spec)
        else:
            merged["functions"][name]["parameters"] = _merge_parameters(
                merged["functions"][name]["parameters"], spec["parameters"]
            )

    for path, spec in current["classes"].items():
        target = merged["classes"].setdefault(path, {"bases": "", "members": {}})
        target["bases"] = ", ".join(
            sorted(set(_split_bases(target["bases"])) | set(_split_bases(spec["bases"])))
        )
        for name, member in spec["members"].items():
            if name not in target["members"]:
                target["members"][name] = copy.deepcopy(member)
            else:
                target["members"][name] = _merge_member(target["members"][name], member)

    return merged


def _load_snapshot():
    if not SNAPSHOT_PATH.exists():
        return _empty_snapshot()
    return json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))


# -- tests -----------------------------------------------------------------


class PluginAPISurfaceTest(unittest.TestCase):
    """The frozen OctoPrint plugin API is still available."""

    @classmethod
    def setUpClass(cls):
        cls.snapshot = _load_snapshot()
        cls.problems = _check_snapshot(cls.snapshot)

    def test_snapshot_is_present(self):
        self.assertTrue(
            SNAPSHOT_PATH.exists(),
            "the plugin API snapshot is missing, restore it from version control",
        )
        self.assertEqual(
            SNAPSHOT_FORMAT,
            self.snapshot.get("format"),
            "the plugin API snapshot has an unexpected format",
        )
        self.assertTrue(
            self.snapshot.get("classes"),
            "the plugin API snapshot contains no classes",
        )

    def _assert_section(self, section):
        problems = self.problems[section]
        self.assertEqual(
            [],
            problems,
            f"Breaking plugin API changes in {section}:\n"
            + "\n".join(f"  - {problem}" for problem in problems),
        )

    def test_modules(self):
        self._assert_section("modules")

    def test_classes(self):
        self._assert_section("classes")

    def test_functions(self):
        self._assert_section("functions")

    def test_metadata(self):
        self._assert_section("metadata")

    def test_plugin_info(self):
        self._assert_section("plugin_info")

    def test_plugin_settings(self):
        self._assert_section("plugin_settings")

    def test_hooks(self):
        self._assert_section("hooks")

    def test_events(self):
        self._assert_section("events")

    def test_permissions(self):
        self._assert_section("permissions")

    def test_entry_point(self):
        self._assert_section("entry_point")


class LegacyPluginTest(unittest.TestCase):
    """A plugin written only against OctoPrint's documented API still loads."""

    @classmethod
    def setUpClass(cls):
        import os

        folder = os.path.join(os.path.dirname(__file__), "_compat_plugins")
        cls.plugin_manager = octoprint.plugin.core.PluginManager(
            [folder],
            [octoprint.plugin.OctoPrintPlugin],
            [],
            plugin_disabled_list=[],
            logging_prefix="compat.",
        )
        cls.plugin_manager.reload_plugins(startup=True, initialize_implementations=False)
        cls.plugin_manager.initialize_implementations()
        cls.plugin = cls.plugin_manager.enabled_plugins["legacy_compat"]
        cls.implementation = cls.plugin.implementation

    def test_metadata(self):
        self.assertEqual("legacy_compat", self.plugin.key)
        self.assertEqual("Compatibility Test Plugin", self.plugin.name)
        self.assertEqual("1.0.0", self.plugin.version)
        self.assertEqual("OctoPrint", self.plugin.author)
        self.assertEqual("https://octoprint.org", self.plugin.url)
        self.assertEqual("AGPLv3", self.plugin.license)
        self.assertEqual(
            "Exercises the public OctoPrint plugin API", self.plugin.description
        )
        self.assertEqual(">=3.11,<4", self.plugin.pythoncompat)

    def test_mixins_are_recognized(self):
        for mixin in (
            octoprint.plugin.StartupPlugin,
            octoprint.plugin.ShutdownPlugin,
            octoprint.plugin.AssetPlugin,
            octoprint.plugin.TemplatePlugin,
            octoprint.plugin.BlueprintPlugin,
            octoprint.plugin.SettingsPlugin,
            octoprint.plugin.EventHandlerPlugin,
            octoprint.plugin.ProgressPlugin,
            octoprint.plugin.WizardPlugin,
            octoprint.plugin.SimpleApiPlugin,
        ):
            self.assertIn(
                self.implementation,
                self.plugin_manager.get_implementations(mixin),
                f"{mixin.__name__} is no longer recognized",
            )

    def test_hooks_are_registered(self):
        hooks = self.plugin_manager.get_hooks("octoprint.comm.protocol.gcode.sent")
        self.assertIn("legacy_compat", hooks)
        self.assertTrue(callable(hooks["legacy_compat"]))

    def test_helpers_are_registered(self):
        helpers = self.plugin_manager.get_helpers("legacy_compat", "compat_helper")
        self.assertEqual("compat", helpers["compat_helper"]())

    def test_call_plugin_reaches_startup_hook(self):
        octoprint.plugin.call_plugin(
            [octoprint.plugin.StartupPlugin],
            "on_startup",
            args=("127.0.0.1", 5000),
            manager=self.plugin_manager,
        )
        self.assertEqual(("127.0.0.1", 5000), self.implementation.started)

    def test_settings_defaults_are_available(self):
        self.assertEqual({"compat": True}, self.implementation.get_settings_defaults())

    def test_blueprint_is_a_flask_blueprint(self):
        import flask

        blueprint = self.implementation.get_blueprint()
        self.assertIsInstance(blueprint, flask.Blueprint)
        self.assertEqual("legacy_compat", blueprint.name)

    def test_simple_api_commands(self):
        self.assertEqual({"ping": []}, self.implementation.get_api_commands())
        self.assertEqual(
            {"template": "legacy_compat_settings.jinja2", "type": "settings"},
            self.implementation.get_template_configs()[0],
        )


class PluginSettingsAccessorTest(unittest.TestCase):
    """The documented PluginSettings accessors are present and usable."""

    def setUp(self):
        self.settings = mock.MagicMock()
        self.plugin_settings = octoprint.plugin.PluginSettings(
            self.settings, "compat", defaults={"foo": "bar"}
        )

    def test_accessors(self):
        for name in (
            "has",
            "get",
            "get_int",
            "get_float",
            "get_boolean",
            "set",
            "set_int",
            "set_float",
            "set_boolean",
            "remove",
            "add_overlay",
            "remove_overlay",
            "getInt",
            "getFloat",
            "getBoolean",
            "setInt",
            "setFloat",
            "setBoolean",
        ):
            self.assertTrue(callable(getattr(self.plugin_settings, name)), name)

    def test_get_prefixes_plugin_path(self):
        self.plugin_settings.get(["foo"])
        self.settings.get.assert_called_once_with(
            ["plugins", "compat", "foo"],
            defaults=self.plugin_settings.defaults,
            preprocessors=self.plugin_settings.get_preprocessors,
        )


# -- command line ----------------------------------------------------------


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update",
        action="store_true",
        help="append newly detected API to the snapshot (never removes)",
    )
    args = parser.parse_args(argv)

    if args.update:
        if not SNAPSHOT_PATH.exists():
            print(
                "Refusing to create a missing snapshot, restore it from version "
                "control instead."
            )
            return 1

        snapshot = _load_snapshot()
        problems = _check_snapshot(snapshot)
        flat = [problem for section in problems.values() for problem in section]
        if flat:
            print("Refusing to update, the plugin API is broken:")
            for problem in flat:
                print(f"  - {problem}")
            return 1

        merged = _merge_snapshot(snapshot, _build_snapshot())
        with SNAPSHOT_PATH.open("w", encoding="utf-8", newline="\n") as snapshot_file:
            snapshot_file.write(json.dumps(merged, indent=2, sort_keys=True) + "\n")
        print(f"Updated {SNAPSHOT_PATH} (append-only)")
        return 0

    result = unittest.main(argv=[sys.argv[0]], exit=False).result
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(_main())
