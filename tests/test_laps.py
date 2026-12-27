"""Tests for get_activity_laps with FIT files made here. Every value is invented."""

import asyncio
import io
import zipfile

import pytest
from garmin_fit_sdk import Encoder, Profile

from garmin_mcp import tools
from garmin_mcp.garmin import GarminError

START = 1_140_000_000  # seconds since the FIT epoch (1989-12-31)


def run(coro):
    return asyncio.run(coro)


def message(kind, **fields):
    return {"mesg_num": Profile["mesg_num"][kind], **fields}


def archive(messages, name="1_ACTIVITY.fit"):
    encoder = Encoder()
    encoder.write_mesg(message(
        "FILE_ID", type="activity", manufacturer="development", product=0,
        time_created=START, serial_number=987654,
    ))
    for m in messages:
        encoder.write_mesg(m)
    return zipped(encoder.close(), name)


def zipped(content, name="1_ACTIVITY.fit"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, bytes(content))
    return buffer.getvalue()


def session(sport="running"):
    return message("SESSION", timestamp=START, start_time=START, sport=sport)


def lap(index, distance, seconds):
    return message(
        "LAP", message_index=index, timestamp=START, start_time=START, sport="running",
        total_distance=distance, total_timer_time=seconds, avg_heart_rate=150,
        start_position_lat=500_000_000, start_position_long=-10_000_000,
        intensity="active", lap_trigger="distance",
    )


def records(minutes, rate, speed, start=START, step=1):
    return [
        message("RECORD", timestamp=start + i, heart_rate=rate, enhanced_speed=speed)
        for i in range(0, minutes * 60, step)
    ]


class FakeService:
    def __init__(self, content):
        self.content = content

    async def call(self, method, activity_id):
        assert (method, activity_id) == ("download_activity", 7)
        return self.content


def laps_of(content):
    return run(tools.get_activity_laps(FakeService(content), 7))


def test_laps_zones_and_pace():
    result = laps_of(archive([
        lap(0, 1000.0, 300.0), lap(1, 500.0, 179.9),
        message("TIME_IN_ZONE", timestamp=START, reference_mesg="lap", reference_index=0,
                time_in_hr_zone=[1, 1, 1]),
        message("TIME_IN_ZONE", timestamp=START, reference_mesg="session", reference_index=0,
                time_in_hr_zone=[10, 200, 270], hr_zone_high_boundary=[120, 140]),
        session(),
    ]))
    data = result["garmin_data"]

    assert data["sport"] == "running"
    assert [x["total_distance"] for x in data["laps"]] == [1000.0, 500.0]
    assert data["laps"][0]["avg_heart_rate"] == 150
    assert data["time_in_zones"] == {
        "time_in_hr_zone": [10, 200, 270], "hr_zone_high_boundary": [120, 140],
    }
    assert result["own_calculations"] == {"lap_pace_per_km": ["5:00", "6:00"]}  # rounds to 6:00, not 5:60
    assert result["warnings"] == []


def test_coordinates_and_serial_number_never_leave_the_file():
    text = str(laps_of(archive([lap(0, 1000.0, 300.0), session()])))
    assert "position" not in text and "500000000" not in text and "987654" not in text


def test_strength_sets_have_no_pace():
    result = laps_of(archive([
        lap(0, 0, 60.0),
        message("SET", timestamp=START, start_time=START, duration=40.0, set_type="active",
                repetitions=10, weight=20.0),
        session("training"),
    ]))
    [one] = result["garmin_data"]["sets"]
    assert (one["repetitions"], one["weight"], one["set_type"]) == (10, 20.0, "active")
    assert result["own_calculations"] is None
    assert any("time_in_zones" in w for w in result["warnings"])


def sets_of(**fields):
    return laps_of(archive([
        lap(0, 0, 60.0),
        message("SET", timestamp=START, start_time=START, duration=40.0, **fields),
        session("training"),
    ]))["garmin_data"]["sets"]


def test_strength_set_names_the_exercise_once():
    # The watch repeats the same exercise three times in every set.
    [one] = sets_of(set_type="active", category=["bench_press"] * 3, category_subtype=[1, 1, 1])
    assert one["exercises"] == [{"category": "bench_press", "name": "barbell_bench_press"}]
    assert "category" not in one and "category_subtype" not in one


def test_strength_set_keeps_different_exercises():
    [one] = sets_of(set_type="active", category=["squat", "row"], category_subtype=[37, 2])
    assert one["exercises"] == [
        {"category": "squat", "name": "goblet_squat"}, {"category": "row", "name": "dumbbell_row"},
    ]


def test_strength_set_without_a_known_name_keeps_the_number():
    [one] = sets_of(set_type="active", category=["bench_press"], category_subtype=[9999])
    assert one["exercises"] == [{"category": "bench_press", "subtype": 9999}]


def test_rest_has_no_exercises():
    [one] = sets_of(set_type="rest")
    assert "exercises" not in one


def test_heart_rate_drift_compares_the_two_halves():
    content = archive([
        *records(15, 150, 3.0),
        # A pause of 10 minutes must not count.
        *records(15, 160, 3.0, start=START + 25 * 60),
        lap(0, 5400.0, 1800.0), session(),
    ])
    drift = laps_of(content)["own_calculations"]["heart_rate_drift"]
    assert drift["percent"] == pytest.approx(6.2, abs=0.11)  # 1 - 150/160
    assert drift["first_half"]["avg_heart_rate"] == pytest.approx(150, abs=0.1)
    assert drift["second_half"]["avg_heart_rate"] == pytest.approx(160, abs=0.1)


def test_heart_rate_drift_needs_twenty_minutes():
    content = archive([*records(15, 150, 3.0), lap(0, 2700.0, 900.0), session()])
    assert "heart_rate_drift" not in laps_of(content)["own_calculations"]


@pytest.mark.parametrize("content,reason", [
    (b"not a zip", "valid ZIP"),
    (zipped(b"<gpx/>", "1.gpx"), "not in FIT format"),
    (zipped(b"garbage" * 10), "not a valid FIT"),
])
def test_unusable_files_give_a_readable_error(content, reason):
    with pytest.raises(GarminError, match=reason):
        laps_of(content)


def test_rejects_invalid_ids():
    with pytest.raises(ValueError):
        run(tools.get_activity_laps(FakeService(b""), 0))
