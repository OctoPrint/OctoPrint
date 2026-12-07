"""
Helpers to identify serial ports by their USB descriptors instead of a device
path like ``/dev/ttyUSB0``, which may change between reboots or when a device is
plugged into a different port.

A *stable port identifier* has the form ``usb:VID:PID[:SERIAL]``, with the USB
vendor and product id as four digit hexadecimal numbers (case insensitive) and
an optional serial number. Such an identifier can be stored in the settings and
resolved back to the device path currently assigned to the device at connection
time.

All functions here work on plain data, the actual enumeration of ports is left
to the caller (see :func:`enumerate_port_infos` for a helper based on pyserial).
"""

__license__ = "GNU Affero General Public License http://www.gnu.org/licenses/agpl.html"
__copyright__ = "Copyright (C) 2025 The OctoPrint Project - Released under terms of the AGPLv3 License"

import logging
import os
from dataclasses import dataclass

logger = logging.getLogger(__name__)

STABLE_ID_PREFIX = "usb:"
"""Prefix marking a port identifier as a stable USB device identifier."""

USB_ID_MAX = 0xFFFF

_EMPTY_VALUES = {None, ""}


def _format_hex(value: int | None) -> str | None:
    if value is None:
        return None
    return f"{value:04X}"


def format_stable_id(vid: int, pid: int, serial_number: str | None = None) -> str:
    """
    Formats a stable port identifier for the given USB vendor and product id.

    If ``serial_number`` is provided, it is appended to the identifier. This is
    necessary to tell multiple devices with the same vendor and product id
    apart.

    .. code-block:: python

       >>> format_stable_id(0x1A86, 0x7523)
       'usb:1A86:7523'
       >>> format_stable_id(0x1A86, 0x7523, "1420")
       'usb:1A86:7523:1420'
    """
    result = f"{STABLE_ID_PREFIX}{vid:04X}:{pid:04X}"
    serial_number = _clean(serial_number)
    if serial_number:
        result += f":{serial_number}"
    return result


def is_stable_id(value) -> bool:
    """Returns ``True`` if ``value`` looks like a stable port identifier."""
    return isinstance(value, str) and value.startswith(STABLE_ID_PREFIX)


def parse_stable_id(value) -> tuple[int, int, str | None] | None:
    """
    Parses a stable port identifier into ``(vendor id, product id, serial number)``.

    Returns ``None`` if ``value`` is not a stable identifier at all, e.g. because
    it is a plain device path or ``"AUTO"``.

    Raises :class:`ValueError` if ``value`` carries the stable identifier prefix
    but is malformed.
    """
    if not is_stable_id(value):
        return None

    parts = value.split(":", 3)
    if len(parts) < 3:
        raise ValueError(f"invalid stable port identifier: {value!r}")

    try:
        vid = int(parts[1], 16)
        pid = int(parts[2], 16)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid stable port identifier: {value!r}") from exc

    if not (0 <= vid <= USB_ID_MAX and 0 <= pid <= USB_ID_MAX):
        raise ValueError(f"invalid stable port identifier: {value!r}")

    serial_number = None
    if len(parts) == 4:
        serial_number = _clean(parts[3])

    return vid, pid, serial_number


def _clean(value):
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    value = value.strip()
    if value in _EMPTY_VALUES or value.lower() == "n/a":
        return None
    return value


def _normalize_port(port: str) -> str:
    # Windows port names are case insensitive (COM3 vs com3)
    return port.upper() if os.name == "nt" else port


@dataclass(frozen=True)
class SerialPortInfo:
    """
    Describes a single serial port and, if available, the USB device behind it.

    ``vid`` and ``pid`` are ``None`` for ports that are not backed by a USB
    device, e.g. plain UARTs or virtual ports.
    """

    port: str
    """Device path of the port, e.g. ``/dev/ttyUSB0`` or ``COM3``."""

    vid: int | None = None
    """USB vendor id, if known."""

    pid: int | None = None
    """USB product id, if known."""

    serial_number: str | None = None
    """Serial number reported by the device, if any."""

    manufacturer: str | None = None
    """Manufacturer string reported by the device, if any."""

    product: str | None = None
    """Product string reported by the device, if any."""

    description: str | None = None
    """Description of the port as reported by the operating system, if any."""

    hwid: str | None = None
    """Hardware id of the port as reported by the operating system, if any."""

    location: str | None = None
    """Physical location of the port as reported by the operating system, if any."""

    @classmethod
    def from_comport(cls, comport) -> "SerialPortInfo":
        """Creates an instance from a ``serial.tools.list_ports.ListPortInfo``."""
        return cls(
            port=comport.device,
            vid=_clean(getattr(comport, "vid", None)),
            pid=_clean(getattr(comport, "pid", None)),
            serial_number=_clean(getattr(comport, "serial_number", None)),
            manufacturer=_clean(getattr(comport, "manufacturer", None)),
            product=_clean(getattr(comport, "product", None)),
            description=_clean(getattr(comport, "description", None)),
            hwid=_clean(getattr(comport, "hwid", None)),
            location=_clean(getattr(comport, "location", None)),
        )

    @property
    def stable_id(self) -> str | None:
        """Stable identifier of the port, or ``None`` if it isn't a USB port."""
        if self.vid is None or self.pid is None:
            return None
        return format_stable_id(self.vid, self.pid, self.serial_number)

    @property
    def label(self) -> str:
        """Human readable label for the port, e.g. for a selection dropdown."""
        parts = []
        if self.manufacturer:
            parts.append(self.manufacturer)
        if self.product and self.product != self.manufacturer:
            parts.append(self.product)

        name = " ".join(parts)
        if not name:
            name = self.description or self.port

        if self.serial_number and self.serial_number not in name:
            name += f" ({self.serial_number})"
        if self.port and self.port not in name:
            name += f" [{self.port}]"
        return name

    def matches(self, vid: int, pid: int, serial_number: str | None = None) -> bool:
        """
        Checks if this port is the USB device described by the given identifiers.

        If ``serial_number`` is provided, it has to match as well (case
        insensitively, as some devices report it inconsistently).
        """
        if self.vid != vid or self.pid != pid:
            return False
        if serial_number is not None:
            return (self.serial_number or "").casefold() == serial_number.casefold()
        return True

    def to_dict(self) -> dict:
        """Returns a JSON serializable representation of the port."""
        return {
            "port": self.port,
            "id": self.stable_id,
            "label": self.label,
            "vid": _format_hex(self.vid),
            "pid": _format_hex(self.pid),
            "serial": self.serial_number,
            "manufacturer": self.manufacturer,
            "product": self.product,
        }


def enumerate_port_infos(ports, comports=None) -> list[SerialPortInfo]:
    """
    Enriches the given port paths with the descriptors reported by pyserial.

    ``ports`` is the ordered list of ports to describe (e.g. the result of
    :func:`octoprint.plugins.serial_connector.serial_comm.serialList`), ports
    without a known descriptor are returned with just their path set.

    ``comports`` can be used to inject an alternative enumerator, mainly for
    tests. It has to return an iterable of ``ListPortInfo`` like objects.
    """
    if comports is None:
        try:
            from serial.tools import list_ports

            comports = list_ports.comports
        except Exception:
            logger.exception("Could not import pyserial's port enumeration")
            comports = None

    available = {}
    if comports is not None:
        try:
            for comport in comports():
                info = SerialPortInfo.from_comport(comport)
                available[_normalize_port(info.port)] = info
        except Exception:
            logger.exception("Error while enumerating serial port descriptors")
            available = {}

    result = []
    seen = set()
    for port in ports:
        key = _normalize_port(port)
        if key in seen:
            continue
        seen.add(key)
        result.append(available.get(key) or SerialPortInfo(port=port))
    return result


def resolve_port(port, port_infos) -> str | None:
    """
    Resolves a stable port identifier to the device path currently in use.

    Plain device paths and any other non-stable value (e.g. ``"AUTO"``) are
    returned unchanged, so existing configurations and clients keep working.
    Returns ``None`` if ``port`` is a stable identifier that doesn't match any
    of the given ports (or is malformed).
    """
    if not is_stable_id(port):
        return port

    try:
        vid, pid, serial_number = parse_stable_id(port)
    except ValueError:
        logger.warning("Ignoring malformed stable port identifier %r", port)
        return None

    matches = [info for info in port_infos if info.matches(vid, pid, serial_number)]
    if not matches:
        return None

    # multiple identical devices without serial number: pick the first by
    # device path so the result is at least deterministic
    return sorted(info.port for info in matches)[0]


def find_port_info(port, port_infos) -> SerialPortInfo | None:
    """
    Returns the descriptor for the given port or stable identifier, if available.
    """
    if not port:
        return None

    resolved = resolve_port(port, port_infos)
    for info in port_infos:
        if resolved is not None and info.port == resolved:
            return info
        if info.port == port or info.stable_id == port:
            return info
    return None
