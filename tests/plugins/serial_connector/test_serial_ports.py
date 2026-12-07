from unittest import mock

import pytest

from octoprint.plugins.serial_connector.ports import (
    SerialPortInfo,
    enumerate_port_infos,
    find_port_info,
    format_stable_id,
    is_stable_id,
    parse_stable_id,
    resolve_port,
)


def test_format_stable_id():
    assert format_stable_id(0x1A86, 0x7523) == "usb:1A86:7523"
    assert format_stable_id(0x1A86, 0x7523, "1420") == "usb:1A86:7523:1420"
    assert format_stable_id(0x1A86, 0x7523, "") == "usb:1A86:7523"
    assert format_stable_id(0x1A86, 0x7523, " 1420 ") == "usb:1A86:7523:1420"


@pytest.mark.parametrize(
    "value, expected",
    [
        ("usb:1A86:7523", (0x1A86, 0x7523, None)),
        ("usb:1a86:7523", (0x1A86, 0x7523, None)),
        ("usb:1A86:7523:1420", (0x1A86, 0x7523, "1420")),
        ("usb:1A86:7523:1420:extra", (0x1A86, 0x7523, "1420:extra")),
        ("usb:1A86:7523:", (0x1A86, 0x7523, None)),
    ],
)
def test_parse_stable_id(value, expected):
    assert parse_stable_id(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "/dev/ttyUSB0",
        "COM3",
        "AUTO",
        None,
        "",
        42,
        "usb",
    ],
)
def test_parse_stable_id_not_a_stable_id(value):
    assert parse_stable_id(value) is None
    assert not is_stable_id(value)


@pytest.mark.parametrize(
    "value",
    [
        "usb:",
        "usb:1A86",
        "usb:1A86:",
        "usb:zzzz:7523",
        "usb:1A86:zzzz",
        "usb:10000:7523",
    ],
)
def test_parse_stable_id_malformed(value):
    with pytest.raises(ValueError):
        parse_stable_id(value)


def test_stable_id_roundtrip():
    info = SerialPortInfo(
        port="/dev/ttyUSB0",
        vid=0x1A86,
        pid=0x7523,
        serial_number="1420",
    )
    assert info.stable_id == "usb:1A86:7523:1420"
    assert parse_stable_id(info.stable_id) == (0x1A86, 0x7523, "1420")


def test_stable_id_requires_usb_ids():
    assert SerialPortInfo(port="/dev/ttyS0").stable_id is None
    assert SerialPortInfo(port="/dev/ttyUSB0", vid=0x1A86).stable_id is None


def test_label():
    info = SerialPortInfo(
        port="/dev/ttyUSB0",
        vid=0x1A86,
        pid=0x7523,
        serial_number="1420",
        manufacturer="QinHeng Electronics",
        product="USB Serial",
    )
    assert info.label == "QinHeng Electronics USB Serial (1420) [/dev/ttyUSB0]"


def test_label_falls_back_to_description():
    info = SerialPortInfo(port="/dev/ttyS0", description="ttyS0")
    assert info.label == "ttyS0 [/dev/ttyS0]"


def test_label_falls_back_to_port():
    assert SerialPortInfo(port="VIRTUAL").label == "VIRTUAL"


def test_label_cleans_empty_values():
    info = SerialPortInfo.from_comport(
        mock.MagicMock(
            device="COM3",
            vid=0x2341,
            pid=0x0043,
            serial_number="n/a",
            manufacturer="Arduino",
            product="",
            description="n/a",
            hwid="USB VID:PID=2341:0043",
            location="1-1",
        )
    )
    assert info.serial_number is None
    assert info.product is None
    assert info.description is None
    assert info.label == "Arduino [COM3]"


def test_to_dict():
    info = SerialPortInfo(
        port="/dev/ttyUSB0",
        vid=0x1A86,
        pid=0x7523,
        serial_number="1420",
        manufacturer="QinHeng Electronics",
        product="USB Serial",
    )
    assert info.to_dict() == {
        "port": "/dev/ttyUSB0",
        "id": "usb:1A86:7523:1420",
        "label": "QinHeng Electronics USB Serial (1420) [/dev/ttyUSB0]",
        "vid": "1A86",
        "pid": "7523",
        "serial": "1420",
        "manufacturer": "QinHeng Electronics",
        "product": "USB Serial",
    }


def test_to_dict_without_usb():
    assert SerialPortInfo(port="VIRTUAL").to_dict() == {
        "port": "VIRTUAL",
        "id": None,
        "label": "VIRTUAL",
        "vid": None,
        "pid": None,
        "serial": None,
        "manufacturer": None,
        "product": None,
    }


def test_enumerate_port_infos():
    comports = [
        mock.MagicMock(
            device="/dev/ttyUSB0",
            vid=0x1A86,
            pid=0x7523,
            serial_number="1420",
            manufacturer="QinHeng Electronics",
            product="USB Serial",
            description="USB Serial",
            hwid="USB VID:PID=1A86:7523",
            location="1-1",
        )
    ]
    result = enumerate_port_infos(
        ["/dev/ttyUSB0", "VIRTUAL", "/dev/ttyUSB0"],
        comports=lambda: comports,
    )
    assert [info.port for info in result] == ["/dev/ttyUSB0", "VIRTUAL"]
    assert result[0].stable_id == "usb:1A86:7523:1420"
    assert result[1].stable_id is None


def test_enumerate_port_infos_handles_errors():
    def comports():
        raise OSError("bzzzt")

    result = enumerate_port_infos(["/dev/ttyUSB0"], comports=comports)
    assert result == [SerialPortInfo(port="/dev/ttyUSB0")]


@pytest.mark.parametrize(
    "port, expected",
    [
        ("/dev/ttyUSB7", "/dev/ttyUSB7"),
        ("COM7", "COM7"),
        ("AUTO", "AUTO"),
        (None, None),
        ("", ""),
    ],
)
def test_resolve_port_passthrough(port, expected):
    assert resolve_port(port, []) == expected


def test_resolve_port_by_vid_pid():
    infos = [
        SerialPortInfo(port="/dev/ttyUSB0", vid=0x0403, pid=0x6001),
        SerialPortInfo(port="/dev/ttyUSB1", vid=0x1A86, pid=0x7523),
    ]
    assert resolve_port("usb:1A86:7523", infos) == "/dev/ttyUSB1"
    assert resolve_port("usb:1a86:7523", infos) == "/dev/ttyUSB1"


def test_resolve_port_by_serial():
    infos = [
        SerialPortInfo(port="/dev/ttyUSB0", vid=0x1A86, pid=0x7523, serial_number="1420"),
        SerialPortInfo(port="/dev/ttyUSB1", vid=0x1A86, pid=0x7523, serial_number="1421"),
    ]
    assert resolve_port("usb:1A86:7523:1421", infos) == "/dev/ttyUSB1"
    assert resolve_port("usb:1A86:7523:1420", infos) == "/dev/ttyUSB0"
    # serial numbers are matched case insensitively
    assert (
        resolve_port(
            "usb:1A86:7523:abcd",
            [
                SerialPortInfo(
                    port="/dev/ttyUSB1",
                    vid=0x1A86,
                    pid=0x7523,
                    serial_number="ABCD",
                )
            ],
        )
        == "/dev/ttyUSB1"
    )


def test_resolve_port_ambiguous_deterministic():
    infos = [
        SerialPortInfo(port="/dev/ttyUSB2", vid=0x1A86, pid=0x7523),
        SerialPortInfo(port="/dev/ttyUSB1", vid=0x1A86, pid=0x7523),
    ]
    assert resolve_port("usb:1A86:7523", infos) == "/dev/ttyUSB1"


def test_resolve_port_not_present():
    infos = [SerialPortInfo(port="/dev/ttyUSB0", vid=0x1A86, pid=0x7523)]
    assert resolve_port("usb:0403:6001", infos) is None
    assert resolve_port("usb:1A86:7523:1420", infos) is None


def test_resolve_port_malformed():
    assert resolve_port("usb:zzzz:7523", []) is None


def test_find_port_info():
    infos = [
        SerialPortInfo(port="/dev/ttyUSB0", vid=0x1A86, pid=0x7523, serial_number="1420")
    ]
    assert find_port_info("usb:1A86:7523:1420", infos) == infos[0]
    assert find_port_info("/dev/ttyUSB0", infos) == infos[0]
    assert find_port_info("usb:0403:6001", infos) is None
    assert find_port_info(None, infos) is None


def test_serial_list_prefers_resolved_stable_id():
    from octoprint.plugins.serial_connector import serial_comm

    def settings_get(path):
        if path == ["plugins", "serial_connector", "additionalPorts"]:
            return []
        if path == ["plugins", "serial_connector", "blocklistedPorts"]:
            return []
        if path == ["printerConnection", "preferred", "connector"]:
            return "serial"
        if path == ["printerConnection", "preferred", "parameters"]:
            return {"port": "usb:1A86:7523"}
        return None

    infos = [SerialPortInfo(port="/dev/ttyUSB1", vid=0x1A86, pid=0x7523)]

    with mock.patch.object(serial_comm, "settings") as settings_getter:
        patched_settings = mock.MagicMock()
        patched_settings.get.side_effect = settings_get
        settings_getter.return_value = patched_settings

        with mock.patch("octoprint.plugin.plugin_manager") as pmgr_getter:
            patched_pmgr = mock.MagicMock()
            patched_pmgr.get_hooks.return_value = {}
            pmgr_getter.return_value = patched_pmgr

            with mock.patch.object(serial_comm, "os") as patched_os:
                scandir_result = []
                for port in ("ttyUSB0", "ttyUSB1"):
                    entry = mock.MagicMock()
                    entry.name = port
                    entry.path = f"/dev/{port}"
                    scandir_result.append(entry)

                patched_os.name = "linux"
                patched_os.scandir.return_value = scandir_result

                with mock.patch.object(
                    serial_comm, "enumerate_port_infos", return_value=infos
                ):
                    assert serial_comm.serialList() == [
                        "/dev/ttyUSB1",
                        "/dev/ttyUSB0",
                    ]


def test_serial_port_descriptors():
    from octoprint.plugins.serial_connector import serial_comm

    infos = [
        SerialPortInfo(
            port="/dev/ttyUSB0",
            vid=0x1A86,
            pid=0x7523,
            serial_number="1420",
            manufacturer="QinHeng Electronics",
            product="USB Serial",
        )
    ]

    with (
        mock.patch.object(serial_comm, "serialList", return_value=["/dev/ttyUSB0"]),
        mock.patch.object(serial_comm, "enumerate_port_infos", return_value=infos),
    ):
        descriptors = serial_comm.serialPortDescriptors()

    assert descriptors == [
        {
            "port": "/dev/ttyUSB0",
            "id": "usb:1A86:7523:1420",
            "label": "QinHeng Electronics USB Serial (1420) [/dev/ttyUSB0]",
            "vid": "1A86",
            "pid": "7523",
            "serial": "1420",
            "manufacturer": "QinHeng Electronics",
            "product": "USB Serial",
        }
    ]


@pytest.mark.parametrize(
    "port, infos, expected",
    [
        ("AUTO", [SerialPortInfo(port="/dev/ttyUSB0")], True),
        ("AUTO", [], False),  # no serial list => no candidates at all
        ("/dev/ttyUSB0", [SerialPortInfo(port="/dev/ttyUSB0")], True),
        ("/dev/ttyUSB1", [SerialPortInfo(port="/dev/ttyUSB0")], False),
        (
            "usb:1A86:7523",
            [SerialPortInfo(port="/dev/ttyUSB0", vid=0x1A86, pid=0x7523)],
            True,
        ),
        (
            "usb:0403:6001",
            [SerialPortInfo(port="/dev/ttyUSB0", vid=0x1A86, pid=0x7523)],
            False,
        ),
    ],
)
def test_connection_preconditions(port, infos, expected):
    """A stable port identifier is only connectable if its device is present."""
    from octoprint.plugins.serial_connector import connector

    ports = [info.port for info in infos]
    with (
        mock.patch.object(connector, "serialList", return_value=ports),
        mock.patch.object(connector, "serialPortInfos", return_value=infos),
    ):
        result = connector.ConnectedSerialPrinter.connection_preconditions_met(
            {"port": port}
        )

    assert result == expected


def test_connection_options_are_additive():
    from octoprint.plugins.serial_connector import connector

    with (
        mock.patch.object(connector, "serialList", return_value=["/dev/ttyUSB0"]),
        mock.patch.object(connector, "baudrateList", return_value=[115200]),
        mock.patch.object(connector, "serialPortDescriptors", return_value=[]),
    ):
        options = connector.ConnectedSerialPrinter.connection_options()

    # existing keys keep their shape for plugins and scripts
    assert options["port"] == ["/dev/ttyUSB0"]
    assert options["baudrate"] == [115200]
    assert "portDescriptors" in options
