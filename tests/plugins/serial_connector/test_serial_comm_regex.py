import pytest


@pytest.mark.parametrize(
    ["command", "expected"],
    [
        ("G28 X0 Y0", False),
        ("M29", True),
        ("M029", True),
        ("M0000000000000000029", True),
        ("foo M29", True),
        ("foo M29 bar", True),
        ("m29", False),
        ("M290", False),
        ("M33", True),
        ("M033", True),
        ("M0000000000000000033", True),
        ("foo M33", True),
        ("foo M33 bar", True),
        ("m33", False),
        ("M330", False),
    ],
)
def test_blocked_while_streaming(command, expected):
    from octoprint.plugins.serial_connector.serial_comm import BLOCKED_WHILE_STREAMING

    actual = BLOCKED_WHILE_STREAMING.search(command)

    assert (actual is not None) == expected
