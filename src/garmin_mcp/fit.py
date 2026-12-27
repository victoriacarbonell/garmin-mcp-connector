"""Reads the original FIT file of an activity: laps, sets and time in zones.

The Personal API only returns aggregated splits, while the file recorded by the
watch holds each lap. It is decoded with Garmin's official FIT SDK.

This module knows nothing about MCP or the network: bytes in, dictionaries out.
Only the fields listed here leave it, so coordinates, device serial numbers and
the user profile stored in the file never do.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from itertools import zip_longest
from typing import Any

from garmin_fit_sdk import Decoder, Profile, Stream

# A 24-hour activity recorded every second takes a few MB. This only protects the
# server's memory from a broken file.
MAX_FIT_BYTES = 50 * 1024 * 1024

# Field names are the FIT SDK's. Units: meters, seconds, m/s, bpm, watts,
# millimeters (oscillation, step length), milliseconds (stance time).
LAP_FIELDS = (
    "start_time", "total_timer_time", "total_elapsed_time", "total_distance",
    "enhanced_avg_speed", "enhanced_max_speed", "avg_heart_rate", "max_heart_rate",
    "avg_running_cadence", "avg_cadence", "avg_power", "normalized_power", "total_ascent",
    "total_descent", "total_calories", "avg_stance_time", "avg_vertical_oscillation",
    "avg_step_length", "intensity", "lap_trigger", "swim_stroke", "num_active_lengths", "avg_swolf",
)  # fmt: skip
SET_FIELDS = ("start_time", "set_type", "duration", "repetitions", "weight")  # weight in kg
ZONE_FIELDS = (
    "time_in_hr_zone", "hr_zone_high_boundary", "hr_calc_type",
    "time_in_power_zone", "power_zone_high_boundary",
)  # fmt: skip


class FitError(Exception):
    """The file cannot be used. The message never includes its content."""


def parse_activity(archive: bytes) -> dict[str, Any]:
    """Decode the ZIP that Garmin returns.

    Returns `sport`, `laps`, `sets`, `time_in_zones` (None if the watch did not
    save it) and `samples`: (time, heart rate, speed) for our own calculations.
    """
    decoder = Decoder(Stream.from_byte_array(bytearray(_fit_bytes(archive))))
    if not decoder.is_fit():
        raise FitError("The original file is not a valid FIT file.")
    messages, errors = decoder.read()
    if errors and not messages.get("lap_mesgs"):
        raise FitError("The original FIT file could not be decoded.")

    sessions = messages.get("session_mesgs", [])
    return {
        "sport": str(sessions[0].get("sport", "")) if sessions else "",
        "laps": [_pick(m, LAP_FIELDS) for m in messages.get("lap_mesgs", [])],
        "sets": [_set(m) for m in messages.get("set_mesgs", [])],
        "time_in_zones": next(
            (
                _pick(m, ZONE_FIELDS)
                for m in messages.get("time_in_zone_mesgs", [])
                if m.get("reference_mesg") == "session"  # the others are per lap
            ),
            None,
        ),
        "samples": [
            (m["timestamp"], m.get("heart_rate"), m.get("enhanced_speed"))
            for m in messages.get("record_mesgs", [])
            if isinstance(m.get("timestamp"), datetime)
        ],
    }


def _fit_bytes(archive: bytes) -> bytes:
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            files = [i for i in z.infolist() if i.filename.lower().endswith(".fit")]
            if not files:
                raise FitError(
                    "The original file is not in FIT format (it may have been imported or added by hand)."
                )
            if files[0].file_size > MAX_FIT_BYTES:
                raise FitError("The original file is too large to read.")
            return z.read(files[0])
    except zipfile.BadZipFile:
        raise FitError("Garmin did not return a valid ZIP file.") from None


def _set(message: dict) -> dict[str, Any]:
    exercises = _exercises(message)
    return {**_pick(message, SET_FIELDS), **({"exercises": exercises} if exercises else {})}


def _exercises(message: dict) -> list[dict[str, Any]]:
    """The exercises of a set, with the names of the FIT SDK.

    The file gives two parallel lists, `category` and `category_subtype`. The watch
    fills them by repeating the same exercise, so repeated pairs are dropped. The
    subtype is a number whose meaning depends on the category; if the SDK has no name
    for it, the number is kept.
    """
    categories = _as_list(message.get("category"))
    subtypes = _as_list(message.get("category_subtype"))
    found: list[dict[str, Any]] = []
    for category, subtype in zip_longest(categories, subtypes):
        if category is None:
            continue
        exercise = {"category": category}
        name = Profile["types"].get(f"{category}_exercise_name", {}).get(subtype)
        if name is not None:
            exercise["name"] = name
        elif subtype is not None:
            exercise["subtype"] = subtype
        if exercise not in found:
            found.append(exercise)
    return found


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _pick(message: dict, fields: tuple[str, ...]) -> dict[str, Any]:
    return {f: _plain(message[f]) for f in fields if message.get(f) is not None}


def _plain(value: Any) -> Any:
    """Dates as ISO text (the FIT format stores them in UTC); the rest untouched."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value
