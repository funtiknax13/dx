"""Synthetic FIT messages distinguish timer pauses, elapsed time and multisport."""

import struct

import pytest

from app.services.fit_service import parse_fit
from app.services.gpx_service import TrackParseError
from tests.test_fit_service import _build_minimal_fit


def append_messages(extra):
    base = _build_minimal_fit()
    header = bytearray(base[:14])
    body = base[14:-2] + extra
    header[4:8] = struct.pack("<I", len(body))
    return bytes(header) + body + b"\x00\x00"


def sessions(*values):
    # Session: start_time, elapsed (scale 1000), timer (scale 1000), distance (scale 100).
    fields = [(2, 4, 0x86), (7, 4, 0x86), (8, 4, 0x86), (9, 4, 0x86)]
    definition = b"\x41\x00\x00" + struct.pack("<H", 18) + bytes([len(fields)])
    definition += b"".join(bytes(f) for f in fields)
    body = definition
    for elapsed, timer, distance in values:
        body += b"\x01" + struct.pack(
            "<IIII", 631065600, int(elapsed * 1000), int(timer * 1000), int(distance * 100)
        )
    return body


def events(values):
    fields = [(253, 4, 0x86), (0, 1, 0x00), (1, 1, 0x00)]
    definition = b"\x42\x00\x00" + struct.pack("<H", 21) + bytes([len(fields)])
    definition += b"".join(bytes(f) for f in fields)
    return definition + b"".join(
        b"\x02" + struct.pack("<IBB", 631065600 + t, 0, k) for t, k in values
    )


def test_watch_uses_timer_and_preserves_elapsed_without_changing_normal_uploads():
    fit = append_messages(sessions((4200, 3000, 8000)))
    parsed = parse_fit(fit, prefer_timer=True)
    assert parsed.duration_seconds == 3000 and parsed.duration_kind == "timer"
    assert parsed.elapsed_seconds == 4200 and parsed.timer_seconds == 3000
    assert parsed.distance_km == 8
    assert parse_fit(fit).duration_seconds == 240


def test_multisport_sums_matching_times_and_distances_including_zero_distance_transition():
    parsed = parse_fit(
        append_messages(sessions((300, 240, 1000), (10, 10, 0), (600, 500, 3000))),
        prefer_timer=True,
    )
    assert parsed.duration_seconds == 750 and parsed.elapsed_seconds == 910
    assert parsed.distance_km == 4


def test_complete_timer_events_exclude_pauses():
    parsed = parse_fit(
        append_messages(events([(0, 0), (60, 1), (180, 0), (240, 4)])), prefer_timer=True
    )
    assert parsed.timer_seconds == 120 and parsed.duration_seconds == 120
    assert parsed.elapsed_seconds == 240


@pytest.mark.parametrize(
    "values",
    [
        [(0, 0), (60, 1), (180, 0)],  # missing final stop
        [(0, 0), (60, 0), (240, 1)],  # duplicate start
        [(60, 0), (0, 1)],  # backwards clock
        [(0, 0), (120, 1), (60, 0), (240, 1)],  # overlapping timer intervals
    ],
)
def test_incomplete_or_inconsistent_pauses_are_not_invented(values):
    parsed = parse_fit(append_messages(events(values)), prefer_timer=True)
    assert parsed.timer_seconds is None and parsed.duration_kind == "elapsed"
    assert parsed.duration_seconds == 240


def test_invalid_summary_timer_falls_back_to_elapsed():
    parsed = parse_fit(append_messages(sessions((300, 500, 1000))), prefer_timer=True)
    assert parsed.timer_seconds is None and parsed.duration_seconds == 300


def test_no_pause_information_is_explicitly_elapsed():
    parsed = parse_fit(_build_minimal_fit(), prefer_timer=True)
    assert parsed.timer_seconds is None and parsed.duration_seconds == 240
    assert parsed.duration_kind == "elapsed"


def test_planned_course_is_not_imported_as_a_recorded_workout():
    definition = b"\x43\x00\x00\x00\x00\x01\x00\x01\x00"
    fit = append_messages(definition + b"\x03\x06")
    with pytest.raises(TrackParseError, match="planned course"):
        parse_fit(fit, prefer_timer=True)
