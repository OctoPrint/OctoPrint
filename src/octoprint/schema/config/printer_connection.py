__license__ = "GNU Affero General Public License http://www.gnu.org/licenses/agpl.html"
__copyright__ = "Copyright (C) 2025 The OctoPrint Project - Released under terms of the AGPLv3 License"

from typing import Any

from octoprint.schema import BaseModel


class PreferredConnection(BaseModel):
    connector: str
    parameters: dict[str, Any] = {}
    """Connector specific parameters, e.g. ``port`` and ``baudrate`` for the serial
    connector.

    The serial connector accepts either a plain device path (``/dev/ttyUSB0``) or a
    stable USB identifier of the form ``usb:VID:PID[:SERIAL]`` that is resolved to the
    currently assigned device path on connect."""


class PrinterConnectionConfig(BaseModel):
    autorefresh: bool = True
    autorefreshInterval: int = 1

    autoconnect: bool = False

    preferred: PreferredConnection = PreferredConnection(
        connector="serial", parameters={"port": None, "baudrate": None}
    )
