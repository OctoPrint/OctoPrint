"""A plugin written only against OctoPrint's public plugin API.

This module is a canary for plugin API compatibility.  It intentionally uses
the legacy module level ``__plugin_*`` metadata interface and only imports
``octoprint.plugin``, exactly like a third party OctoPrint plugin would.  Do
not modernize it to DecaPrint specific APIs and do not change its imports: if
this plugin stops loading, real OctoPrint plugins will stop working too.
"""

import flask

import octoprint.plugin


class LegacyCompatPlugin(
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
    def __init__(self):
        super().__init__()
        octoprint.plugin.OctoPrintPlugin.__init__(self)
        self.started = None
        self.shut_down = False
        self.events = []
        self.progress = None

    # StartupPlugin / ShutdownPlugin

    def on_startup(self, host, port):
        self.started = (host, port)

    def on_shutdown(self):
        self.shut_down = True

    # AssetPlugin / TemplatePlugin

    def get_assets(self):
        return {"js": ["js/legacy_compat.js"]}

    def get_template_configs(self):
        return [
            {
                "type": "settings",
                "template": "legacy_compat_settings.jinja2",
            }
        ]

    # BlueprintPlugin

    def get_blueprint(self):
        return flask.Blueprint("legacy_compat", __name__)

    # SettingsPlugin

    def get_settings_defaults(self):
        return {"compat": True}

    # EventHandlerPlugin / ProgressPlugin

    def on_event(self, event, payload):
        self.events.append((event, payload))

    def on_print_progress(self, storage, path, progress):
        self.progress = (storage, path, progress)

    # WizardPlugin

    def is_wizard_required(self):
        return False

    def get_wizard_version(self):
        return 1

    def get_wizard_details(self):
        return {}

    # SimpleApiPlugin

    def get_api_commands(self):
        return {"ping": []}

    def on_api_command(self, command, data):
        return None

    def on_api_get(self, request):
        return flask.jsonify(ping="pong")


def _on_gcode_sent(comm_instance, phase, cmd, cmd_type, gcode, *args, **kwargs):
    return None


def _compat_helper():
    return "compat"


__plugin_name__ = "Compatibility Test Plugin"
__plugin_version__ = "1.0.0"
__plugin_author__ = "OctoPrint"
__plugin_url__ = "https://octoprint.org"
__plugin_description__ = "Exercises the public OctoPrint plugin API"
__plugin_license__ = "AGPLv3"
__plugin_pythoncompat__ = ">=3.11,<4"
__plugin_implementation__ = LegacyCompatPlugin()
__plugin_hooks__ = {"octoprint.comm.protocol.gcode.sent": _on_gcode_sent}
__plugin_helpers__ = {"compat_helper": _compat_helper}
