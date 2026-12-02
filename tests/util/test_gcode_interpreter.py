import logging

import pytest

from octoprint.util.gcodeInterpreter import GcodeInterpreter


@pytest.mark.parametrize(
    ["content"],
    [
        ("M218 T0 X10 Y0",),
        ("M218 T9 X10 Y0",),
        ("T0",),
        ("T9",),
    ],
)
def test_extruder_within_range(content, caplog):
    with caplog.at_level(logging.DEBUG, logger="octoprint.util.gcodeInterpreter"):
        g = GcodeInterpreter()
        g._load([content], max_extruders=10)
    assert "extruder range" not in caplog.text


@pytest.mark.parametrize(
    ["content"],
    [
        ("M218 T10 X10 Y0",),
        ("M218 T-1 X10 Y0",),
        ("T10",),
    ],
)
def test_extruder_out_of_range(content, caplog):
    with caplog.at_level(logging.DEBUG, logger="octoprint.util.gcodeInterpreter"):
        g = GcodeInterpreter()
        g._load([content], max_extruders=10)
    assert "extruder range" in caplog.text
