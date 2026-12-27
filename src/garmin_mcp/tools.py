"""Logic of the tools.

This module knows nothing about MCP: these are plain functions that take a
`GarminService` and return dictionaries. That makes them testable with pytest
without starting a server, and `server.py` only has to expose them.

Every response has the same shape, to follow the project rule of separating
Garmin data from our own calculations:

    {
      "source": "Garmin Connect Personal API",
      "garmin_data": {...},         # as returned by Garmin (trimmed, values untouched)
      "own_calculations": None,     # only some tools compute something
      "warnings": [...]             # e.g. a section that failed
    }

Field names used here come from the official Swagger (v1.0.0).
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .fit import FitError, parse_activity
from .garmin import GarminError, GarminService

SOURCE = "Garmin Connect Personal API"

# Activity list fields we keep. The Swagger documents ~190 fields per activity
# (diving, cycling power, social data...): returning all of them would burn
# assistant context for nothing.
ACTIVITY_LIST_FIELDS = (
    "activityId", "activityName", "startTimeLocal", "activityType", "locationName",
    "distance", "duration", "movingDuration", "elevationGain", "averageSpeed",
    "calories", "averageHR", "maxHR", "steps",
    "aerobicTrainingEffect", "anaerobicTrainingEffect", "trainingEffectLabel",
    "activityTrainingLoad", "moderateIntensityMinutes", "vigorousIntensityMinutes",
    "differenceBodyBattery", "totalSets", "totalReps", "vO2MaxValue",
)  # fmt: skip

# Account identifiers, social data and coordinates that no response needs.
_DROP_KEYS = frozenset({
    "userProfilePK", "userProfilePk", "userProfileId", "ownerId", "ownerDisplayName",
    "ownerFullName", "ownerProfileImageUrlSmall", "ownerProfileImageUrlMedium",
    "ownerProfileImageUrlLarge",
    # Activity details metadata: full name, display name and profile image URLs.
    "userInfoDto",
    # Exact start and end coordinates (activity and splits): they can reveal where
    # the owner lives. The city (locationName) is kept.
    "startLatitude", "startLongitude", "endLatitude", "endLongitude",
})  # fmt: skip

# Range limits documented in the Swagger (days, both ends included).
RANGE_METRICS: dict[str, tuple[str, int | None]] = {
    "daily_summary": ("get_daily_summaries", 365),  # "up to a maximum of 1 year"
    "sleep": ("get_daily_sleep_summaries", 31),
    "hrv": ("get_daily_hrv_summaries", None),  # the Swagger documents no limit
    "hydration": ("get_daily_hydration", 31),
}
# Hydration only has data if it is logged by hand, so it has to be asked for.
DEFAULT_RANGE_METRICS = ("daily_summary", "sleep", "hrv")

# Fields get_health_range keeps for each day, as a nested spec: a set lists the
# keys kept from a dict, a dict maps a key to the spec of its value. A full day
# is ~6,000 characters (feedback messages, "optimal" ranges, timestamps...); a
# 31-day range would use a large share of the assistant's context just to look
# at trends. get_daily_health still returns one day in full. Names come from
# real responses of the Personal API.
RANGE_FIELDS: dict[str, Any] = {
    "daily_summary": {
        "calendarDate": None,
        "movement": {
            "steps": {"value", "goal", "distanceInMeters"},
            "floorsAscended": {"value"},
        },
        "calories": {"burnedTotal", "burnedActive"},
        "heartRate": {"restingValue", "minValue", "maxValue"},
        "stress": {"avgLevel", "maxLevel", "qualifier"},
        "bodyBattery": {"minValue", "maxValue", "chargedValue", "drainedValue"},
        "intensityMinutes": {"moderate", "vigorous"},
        "pulseOx": {"avgValue"},
        "respiration": {"avgValue"},
    },
    "sleep": {
        "calendarDate": None,
        "sleepTimeSeconds": None,
        "deepSleepSeconds": None,
        "lightSleepSeconds": None,
        "remSleepSeconds": None,
        "awakeSleepSeconds": None,
        "awakeCount": None,
        "avgHeartRate": None,
        "averageSpO2Value": None,
        "averageRespirationValue": None,
        "avgSleepStress": None,
        "sleepScores": {"overall": {"value", "qualifierKey"}},
    },
    # Already small (~300 characters a day): returned as Garmin sends it.
    "hrv": None,
    "hydration": None,
}


def _parse_date(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must use the YYYY-MM-DD format (got: {value!r}).") from None


def _parse_range(start_date: str, end_date: str) -> tuple[date, date, int]:
    start = _parse_date(start_date, "start_date")
    end = _parse_date(end_date, "end_date")
    if end < start:
        raise ValueError("end_date cannot be earlier than start_date.")
    return start, end, (end - start).days + 1


def _clean(value: Any) -> Any:
    """Remove null values and the keys in _DROP_KEYS. Never alters a value."""
    if isinstance(value, dict):
        return {
            k: _clean(v) for k, v in value.items() if v is not None and k not in _DROP_KEYS
        }
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def _pick(value: Any, spec: Any) -> Any:
    """Keep only the fields named in `spec` (see RANGE_FIELDS). Never alters a value.

    Lists are walked item by item. A dict whose keys the spec does not name is
    treated as a container (e.g. {"data": [...]}) and each of its values is picked.
    """
    if spec is None:
        return value
    if isinstance(value, list):
        return [_pick(v, spec) for v in value]
    if not isinstance(value, dict):
        return value
    names = spec if isinstance(spec, (set, frozenset)) else set(spec)
    if not names & value.keys():
        return {k: _pick(v, spec) for k, v in value.items() if isinstance(v, (list, dict))}
    if isinstance(spec, dict):
        return {k: _pick(value[k], sub) for k, sub in spec.items() if k in value}
    return {k: value[k] for k in spec if k in value}


def _envelope(
    data: Any, warnings: list[str] | None = None, own_calculations: Any = None
) -> dict[str, Any]:
    return {
        "source": SOURCE,
        "garmin_data": data,
        "own_calculations": own_calculations,
        "warnings": warnings or [],
    }


async def _sections(calls: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Run several queries and tolerate some of them failing (noted in `warnings`)."""
    results = await asyncio.gather(*calls.values(), return_exceptions=True)
    data: dict[str, Any] = {}
    warnings: list[str] = []
    for name, result in zip(calls, results):
        if isinstance(result, GarminError):
            warnings.append(f"{name}: {result}")
        elif isinstance(result, BaseException):
            raise result
        else:
            data[name] = _clean(result)
    if not data and warnings:
        raise GarminError(" | ".join(warnings))
    return data, warnings


# The official client only exposes some of the filters documented in the Swagger,
# so the search goes through its generic get() method.
_SEARCH_PATH = "/activitylist-service/activities/search/activities"

# Values the Swagger names for `sortBy`. Without one, Garmin sorts by start date.
SORT_FIELDS = ("name", "distance", "duration")


async def _search(service: GarminService, **params: Any) -> list[dict[str, Any]]:
    """Search activities. Parameters use Garmin's names; the ones left as None are not sent."""
    raw = await service.call(
        "get", _SEARCH_PATH, params={k: v for k, v in params.items() if v is not None}
    )
    return [a for a in (raw or []) if isinstance(a, dict)]


def _check_bounds(name: str, low: int | None, high: int | None) -> None:
    if (low is not None and low < 0) or (high is not None and high < 0):
        raise ValueError(f"{name} limits cannot be negative.")
    if low is not None and high is not None and low > high:
        raise ValueError(f"min_{name} cannot be greater than max_{name}.")


async def list_activities(
    service: GarminService,
    start_date: str,
    end_date: str,
    activity_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
    *,
    activity_subtype: str | None = None,
    event_type: str | None = None,
    text: str | None = None,
    min_distance: int | None = None,
    max_distance: int | None = None,
    min_duration: int | None = None,
    max_duration: int | None = None,
    sort_by: str | None = None,
    ascending: bool = False,
) -> dict[str, Any]:
    start, end, _ = _parse_range(start_date, end_date)
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")
    if offset < 0:
        raise ValueError("offset cannot be negative.")
    _check_bounds("distance", min_distance, max_distance)
    _check_bounds("duration", min_duration, max_duration)
    if sort_by and sort_by not in SORT_FIELDS:
        raise ValueError(f"Invalid sort_by: {sort_by!r}. Options: {list(SORT_FIELDS)}.")
    found = await _search(
        service,
        start=offset,
        limit=limit,
        startDate=start.isoformat(),
        endDate=end.isoformat(),
        activityType=activity_type or None,
        activitySubType=activity_subtype or None,
        eventType=event_type or None,
        search=text or None,
        minDistance=min_distance,
        maxDistance=max_distance,
        minDuration=min_duration,
        maxDuration=max_duration,
        sortBy=sort_by or None,
        sortOrder="asc" if ascending else None,  # Garmin's default is "desc"
    )
    activities = [_clean({k: a[k] for k in ACTIVITY_LIST_FIELDS if k in a}) for a in found]
    warnings = []
    if len(activities) == limit:
        warnings.append(
            f"Limit reached ({limit}). There may be more: repeat with offset={offset + limit}."
        )
    return _envelope({"activities": activities}, warnings)


async def get_activity(
    service: GarminService, activity_id: int, include_workouts: bool = False
) -> dict[str, Any]:
    if activity_id <= 0:
        raise ValueError("activity_id must be a positive integer.")
    calls = {"activity": service.call("get_activity", activity_id)}
    if include_workouts:
        calls["workouts"] = service.call("get_activity_workouts", activity_id)
    data, warnings = await _sections(calls)
    return _envelope(data, warnings)


async def get_daily_health(
    service: GarminService, day: str, include_hrv_readings: bool = False
) -> dict[str, Any]:
    d = _parse_date(day, "date").isoformat()
    data, warnings = await _sections({
        # Daily summary: steps, calories, heart rate (incl. resting), stress, Body Battery...
        "daily_summary": service.call("get_daily_summaries", d, d),
        "sleep": service.call("get_daily_sleep", d),
        "hrv": service.call("get_daily_hrv", d),
    })
    hrv = data.get("hrv")
    if not include_hrv_readings and isinstance(hrv, dict) and "hrvReadings" in hrv:
        # Readings every 5 minutes through the night: a lot of volume. On demand only.
        del hrv["hrvReadings"]
        warnings.append("hrv: 5-minute readings omitted (pass include_hrv_readings=true to get them).")
    return _envelope(data, warnings)


def _has_values(value: Any) -> bool:
    """False for None, {}, [] and containers that only hold those, e.g. {"data": []}."""
    if isinstance(value, dict):
        return any(_has_values(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_values(v) for v in value)
    return value is not None


async def get_health_range(
    service: GarminService, start_date: str, end_date: str, metrics: list[str] | None = None
) -> dict[str, Any]:
    start, end, days = _parse_range(start_date, end_date)
    selected = metrics or list(DEFAULT_RANGE_METRICS)
    unknown = [m for m in selected if m not in RANGE_METRICS]
    if unknown:
        raise ValueError(f"Invalid metrics: {unknown}. Options: {list(RANGE_METRICS)}.")
    for metric in selected:
        max_days = RANGE_METRICS[metric][1]
        if max_days is not None and days > max_days:
            raise ValueError(
                f"'{metric}' allows at most {max_days} days per query (Garmin limit); "
                f"{days} were requested. Split the range into several calls."
            )
    data, warnings = await _sections({
        m: service.call(RANGE_METRICS[m][0], start.isoformat(), end.isoformat()) for m in selected
    })
    warnings += [
        f"{m}: Garmin has no data between {start} and {end}."
        for m, v in data.items()
        if not _has_values(v)
    ]
    return _envelope({m: _pick(v, RANGE_FIELDS[m]) for m, v in data.items()}, warnings)


# HTTP statuses that, for the menstrual cycle endpoints, most likely mean that
# cycle tracking is not set up for the account. Garmin does not document this:
# it is our reading of 400/403/404. Other errors (401 expired key, 429, 5xx,
# network) are handled like in every other tool.
CYCLE_NOT_SET_UP_STATUSES = frozenset({400, 403, 404})
_CYCLE_NOT_SET_UP_HINT = (
    "This may mean menstrual cycle tracking is not set up in Garmin Connect for this account."
)


class _CycleNotSetUp:
    """Marks a section whose request failed in a way that suggests tracking is off."""

    def __init__(self, error: GarminError) -> None:
        self.error = error


async def _cycle_section(call: Any) -> Any:
    try:
        return await call
    except GarminError as exc:
        if exc.status_code in CYCLE_NOT_SET_UP_STATUSES:
            return _CycleNotSetUp(exc)
        raise


# The owner lives in Spain. The hosting platform runs in UTC, so "today" is
# computed in Spanish time; otherwise it would still be yesterday between
# midnight and 01:00 (02:00 in summer).
OWNER_TIMEZONE = ZoneInfo("Europe/Madrid")

# Fields of the day log that are deliberately never returned: free-text notes and
# sexual activity. The owner chose not to send them to any AI assistant.
CYCLE_PRIVATE_FIELDS = frozenset({"notes", "sexDrive", "sexualActivity"})


def _today(now: datetime | None = None) -> date:
    """Today's date in Spain. `now` (timezone-aware) is only passed by tests."""
    return (now or datetime.now(timezone.utc)).astimezone(OWNER_TIMEZONE).date()


def _drop_private_cycle_fields(value: Any) -> Any:
    """Remove CYCLE_PRIVATE_FIELDS at any depth, wherever Garmin puts them."""
    if isinstance(value, dict):
        return {k: _drop_private_cycle_fields(v) for k, v in value.items() if k not in CYCLE_PRIVATE_FIELDS}
    if isinstance(value, list):
        return [_drop_private_cycle_fields(v) for v in value]
    return value


async def get_menstrual_cycle(service: GarminService, day: str) -> dict[str, Any]:
    d = _parse_date(day, "date").isoformat()
    data, warnings = await _sections({
        # Cycle summary for that date: phase, day in cycle, predictions...
        "summary": _cycle_section(service.call("get_menstrual_cycle_summary", d)),
        # Details of that date: logged data, the summary for that day and, for
        # pregnancy tracking, weight goals. `todayDate` anchors the predictions.
        "day_view": _cycle_section(
            service.call("get_menstrual_cycle_day_view", d, _today().isoformat())
        ),
    })
    for name in list(data):
        value = data[name] = _drop_private_cycle_fields(data[name])
        if isinstance(value, _CycleNotSetUp):
            del data[name]
            warnings.append(f"{name}: {value.error} {_CYCLE_NOT_SET_UP_HINT}")
        elif value is None or value == {} or value == []:
            del data[name]
            warnings.append(f"{name}: Garmin returned no data for {d}. {_CYCLE_NOT_SET_UP_HINT}")
    return _envelope(data, warnings)


# --- get_fitness_metrics --------------------------------------------------------


async def get_fitness_metrics(
    service: GarminService, start_date: str, end_date: str
) -> dict[str, Any]:
    start, end, _ = _parse_range(start_date, end_date)
    data, warnings = await _sections({
        "vo2_max": service.call("get_daily_vo2_max", start.isoformat(), end.isoformat()),
        # The latest value known on that date, not one per day.
        "fitness_age": service.call("get_fitness_age", end.isoformat()),
        # Current configuration: Garmin does not give past ones.
        "heart_rate_zones": service.call("get_heart_rate_zones"),
    })
    for name in list(data):
        if not data[name]:
            del data[name]
            warnings.append(f"{name}: Garmin returned no data.")
    return _envelope(data, warnings)


# --- get_training_summary (own calculations) ------------------------------------

MAX_SUMMARY_DAYS = 366
_SUMMARY_PAGE_SIZE = 100
_SUMMARY_MAX_PAGES = 30

# Name of each total -> activity field it adds up.
SUMMARY_FIELDS = {
    "distance_meters": "distance",
    "duration_seconds": "duration",
    "elevation_gain_meters": "elevationGain",
    "calories": "calories",
    "moderate_intensity_minutes": "moderateIntensityMinutes",
    "vigorous_intensity_minutes": "vigorousIntensityMinutes",
    "training_load": "activityTrainingLoad",
}
_BY_TYPE_FIELDS = ("distance_meters", "duration_seconds")


async def _all_activities(
    service: GarminService, start: date, end: date, activity_type: str | None
) -> tuple[list[dict[str, Any]], bool]:
    """Every activity in the range, and whether the list is complete.

    It reads pages until an empty one: Garmin does not document a maximum page
    size, so a short page does not prove that there are no more.
    """
    found: dict[Any, dict[str, Any]] = {}  # by id: pages can overlap if one is uploaded meanwhile
    offset = 0
    for _ in range(_SUMMARY_MAX_PAGES):
        page = await _search(
            service,
            start=offset,
            limit=_SUMMARY_PAGE_SIZE,
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            activityType=activity_type or None,
        )
        if not page:
            return list(found.values()), True
        found.update((a.get("activityId"), a) for a in page)
        offset += len(page)
    return list(found.values()), False


def _total(activities: list[dict[str, Any]], field: str) -> float | None:
    """Sum of a field. None (unknown, not zero) if there are activities but none has it."""
    values = [a[field] for a in activities if a.get(field) is not None]
    if activities and not values:
        return None
    return round(sum(values), 1)


def _totals(activities: list[dict[str, Any]]) -> dict[str, Any]:
    by_type: dict[str, list[dict[str, Any]]] = {}
    for a in activities:
        by_type.setdefault((a.get("activityType") or {}).get("typeKey", "unknown"), []).append(a)
    return {
        "activities": len(activities),
        **{name: _total(activities, field) for name, field in SUMMARY_FIELDS.items()},
        "by_type": {
            key: {
                "activities": len(group),
                **{name: _total(group, SUMMARY_FIELDS[name]) for name in _BY_TYPE_FIELDS},
            }
            for key, group in sorted(by_type.items())
        },
    }


def _weeks(activities: list[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """Totals per week, Monday to Sunday. Weeks without activities are included, as zeros."""
    today = _today()
    weeks = []
    monday = start - timedelta(days=start.weekday())
    while monday <= end:
        sunday = monday + timedelta(days=6)
        first, last = max(monday, start), min(sunday, end)
        inside = [
            a for a in activities
            if first.isoformat() <= str(a.get("startTimeLocal", ""))[:10] <= last.isoformat()
        ]
        weeks.append({
            "from": first.isoformat(),
            "to": last.isoformat(),
            # False when the range cuts the week or the week is not over yet.
            "full_week": first == monday and last == sunday and sunday < today,
            **_totals(inside),
        })
        monday += timedelta(days=7)
    return weeks


def _change(current: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for name in ("activities", *SUMMARY_FIELDS):
        now, before = current[name], previous[name]
        if now is None or before is None:
            result[name] = None
            continue
        result[name] = {
            "difference": round(now - before, 1),
            # No percentage from zero.
            "percent": round((now - before) / before * 100, 1) if before else None,
        }
    return result


async def get_training_summary(
    service: GarminService,
    start_date: str,
    end_date: str,
    activity_type: str | None = None,
    compare_from: str | None = None,
) -> dict[str, Any]:
    start, end, days = _parse_range(start_date, end_date)
    if days > MAX_SUMMARY_DAYS:
        raise ValueError(f"The range allows at most {MAX_SUMMARY_DAYS} days; {days} were requested.")
    previous: tuple[date, date] | None = None
    if compare_from:
        other = _parse_date(compare_from, "compare_from")
        previous = (other, other + timedelta(days=days - 1))
        if previous[1] >= start:
            raise ValueError(
                f"The period to compare ({previous[0]} to {previous[1]}) has the same length "
                "as the main one and must end before start_date."
            )

    warnings: list[str] = []
    if end >= _today():
        warnings.append("The period includes today or future days: its totals are not final.")

    async def totals_of(first: date, last: date) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        activities, complete = await _all_activities(service, first, last, activity_type)
        if not complete:
            warnings.append(f"Too many activities from {first} to {last}: the totals are partial.")
        with_load = sum(a.get("activityTrainingLoad") is not None for a in activities)
        if with_load < len(activities):
            warnings.append(
                f"training_load: Garmin reports it for {with_load} of {len(activities)} "
                f"activities from {first} to {last}."
            )
        return activities, {"from": first.isoformat(), "to": last.isoformat(), **_totals(activities)}

    activities, current = await totals_of(start, end)
    result: dict[str, Any] = {"period": current, "weeks": _weeks(activities, start, end)}
    if previous:
        _, before = await totals_of(*previous)
        result["compared_period"] = before
        result["change"] = _change(current, before)
    return _envelope(None, warnings, own_calculations=result)


# --- get_activity_laps ----------------------------------------------------------

_PACE_SPORTS = frozenset({"running", "walking", "hiking"})
# Longer gaps between two samples are pauses, not slow recording.
_MAX_SAMPLE_GAP_SECONDS = 10
_MIN_DRIFT_SECONDS = 20 * 60


def _pace(distance: float | None, seconds: float | None) -> str | None:
    """Minutes per kilometer as "m:ss"."""
    if not distance or not seconds:
        return None
    total = round(seconds / distance * 1000)
    return f"{total // 60}:{total % 60:02d}"


def _heart_rate_drift(samples: list[tuple[datetime, Any, Any]]) -> dict[str, Any] | None:
    """Loss of speed per heartbeat between the two halves of the moving time.

    None when there are fewer than 20 minutes with both heart rate and speed.
    """
    rows = []  # (seconds, heart rate, speed)
    for (before, _, _), (now, rate, speed) in zip(samples, samples[1:]):
        gap = (now - before).total_seconds()
        if 0 < gap <= _MAX_SAMPLE_GAP_SECONDS and rate and speed:
            rows.append((gap, rate, speed))
    total = sum(r[0] for r in rows)
    if total < _MIN_DRIFT_SECONDS:
        return None

    halves: tuple[list, list] = ([], [])
    elapsed = 0.0
    for row in rows:
        halves[elapsed >= total / 2].append(row)
        elapsed += row[0]
    summary = []
    for half in halves:
        seconds = sum(r[0] for r in half)
        rate = sum(r[0] * r[1] for r in half) / seconds
        speed = sum(r[0] * r[2] for r in half) / seconds
        summary.append((rate, speed))
    (rate_1, speed_1), (rate_2, speed_2) = summary
    first, second = speed_1 / rate_1, speed_2 / rate_2
    return {
        "percent": round((first - second) / first * 100, 1),
        "first_half": {"avg_heart_rate": round(rate_1, 1), "avg_speed": round(speed_1, 3)},
        "second_half": {"avg_heart_rate": round(rate_2, 1), "avg_speed": round(speed_2, 3)},
    }


async def get_activity_laps(service: GarminService, activity_id: int) -> dict[str, Any]:
    if activity_id <= 0:
        raise ValueError("activity_id must be a positive integer.")
    archive = await service.call("download_activity", activity_id)
    try:
        # Decoding is pure computation: in a thread, so other requests are not blocked.
        parsed = await asyncio.to_thread(parse_activity, archive)
    except FitError as exc:
        raise GarminError(str(exc)) from None

    data: dict[str, Any] = {"sport": parsed["sport"], "laps": parsed["laps"]}
    warnings = []
    if parsed["sets"]:
        data["sets"] = parsed["sets"]
    if parsed["time_in_zones"]:
        data["time_in_zones"] = parsed["time_in_zones"]
    else:
        warnings.append("time_in_zones: the watch did not save it in this activity.")

    own: dict[str, Any] = {}
    if parsed["sport"] in _PACE_SPORTS:
        own["lap_pace_per_km"] = [
            _pace(lap.get("total_distance"), lap.get("total_timer_time")) for lap in parsed["laps"]
        ]
    drift = _heart_rate_drift(parsed["samples"])
    if drift:
        own["heart_rate_drift"] = drift
    return _envelope(data, warnings, own_calculations=own or None)


# --- get_body_composition -------------------------------------------------------

MAX_WEIGHT_DAYS = 364  # documented for the weight endpoints

_WEIGHT_FIELDS = frozenset({
    "calendarDate", "weight", "bmi", "bodyFat", "bodyWater", "boneMass", "muscleMass",
    "physiqueRating", "visceralFat", "metabolicAge", "weightDelta",
})  # fmt: skip
_WEIGHT_SPEC = {
    "dailyWeightSummaries": {
        "summaryDate": None,
        "numOfWeightEntries": None,
        "minWeight": None,
        "maxWeight": None,
        "latestWeight": _WEIGHT_FIELDS,
    },
    "totalAverage": _WEIGHT_FIELDS,
    # The closest measurements outside the range, for context.
    "previousDateWeight": _WEIGHT_FIELDS,
    "nextDateWeight": _WEIGHT_FIELDS,
}


async def get_body_composition(
    service: GarminService, start_date: str, end_date: str
) -> dict[str, Any]:
    start, end, days = _parse_range(start_date, end_date)
    if days > MAX_WEIGHT_DAYS:
        raise ValueError(f"The range allows at most {MAX_WEIGHT_DAYS} days; {days} were requested.")
    dates = (start.isoformat(), end.isoformat())
    data, warnings = await _sections({
        "weight": service.call("get_weight_measurements", *dates),
        "goals": service.call("get_effective_weight_goals", *dates),
    })
    if "weight" in data:
        data["weight"] = _pick(data["weight"], _WEIGHT_SPEC)
        if not (data["weight"] or {}).get("dailyWeightSummaries"):
            warnings.append("weight: no measurements between these dates.")
    return _envelope(data, warnings)


# --- get_nutrition --------------------------------------------------------------

_FOOD_SPEC = {
    "dailyNutritionContent": None,
    "dailyNutritionGoals": None,
    "mealDetails": {
        "meal": {"mealName"},
        "mealNutritionContent": None,
        # Without images, internal ids and the other serving sizes of each food.
        "loggedFoods": {
            "mealTime": None,
            "servingQty": None,
            "foodMetaData": {"foodName", "brandName"},
            "nutritionContent": {
                "servingUnit", "numberOfUnits", "calories", "carbs", "protein", "fat",
                "saturatedFat", "fiber", "sugar", "sodium",
            },
        },
    },
}  # fmt: skip


async def _food_log(service: GarminService, day: str) -> Any:
    """The food log, or None if Garmin answers HTTP 500.

    That is what it answered for an account that had never logged food. Garmin does
    not document it, so get_nutrition words it as the likely cause, not as a fact.
    """
    try:
        return await service.call("get_daily_food_logs", day)
    except GarminError as exc:
        if exc.status_code == 500:
            return None
        raise


async def get_nutrition(service: GarminService, day: str) -> dict[str, Any]:
    d = _parse_date(day, "date").isoformat()
    data, warnings = await _sections({
        "food": _food_log(service, d),
        "hydration": service.call("get_daily_hydration", d, d),
    })
    if "food" in data and data["food"] is None:
        del data["food"]
        warnings.append(
            f"food: there is no food log for {d}. Most likely, food has never been logged in "
            "Garmin Connect. If it has, Garmin may be failing: try again later."
        )
    elif "food" in data:
        data["food"] = _pick(data["food"], _FOOD_SPEC)
        meals = (data["food"] or {}).get("mealDetails") or []
        if not any(meal.get("loggedFoods") for meal in meals):
            warnings.append(f"food: nothing was logged on {d}. It does not mean nothing was eaten.")
    if "hydration" in data and not any(h.get("valueInML") for h in data["hydration"] or []):
        warnings.append(f"hydration: nothing was logged on {d}. It does not mean nothing was drunk.")
    return _envelope(data, warnings)


# --- get_intraday ---------------------------------------------------------------

# Without `chunks`, Garmin sends only a few Body Battery points for the whole day.
# With it, the lowest and highest reading of each interval: 24 gives one per hour.
_BODY_BATTERY_CHUNKS = 24

# Metric -> (client method, arguments for a day, summary fields kept, list of
# readings, list describing its columns, name of the value column).
_INTRADAY: dict[str, tuple] = {
    "heart_rate": (
        "get_daily_heart_rate", lambda d: ((d,), {}),
        {"minHeartRate", "maxHeartRate", "restingHeartRate", "lastSevenDaysAvgRestingHeartRate"},
        "heartRateValues", "heartRateValueDescriptors", "heartrate",
    ),
    "body_battery": (
        "get_daily_body_battery", lambda d: ((d, d), {"chunks": _BODY_BATTERY_CHUNKS}),
        {
            "charged": None,
            "drained": None,
            "bodyBatteryActivityEvent": {
                "eventType", "eventStartTimeGmt", "durationInMilliseconds", "bodyBatteryImpact",
                "shortFeedback",
            },
        },
        "bodyBatteryValuesArray", "bodyBatteryValueDescriptorDTOList", "bodybatterylevel",
    ),
    "spo2": (
        "get_daily_spo2", lambda d: ((d,), {}),
        {"averageSpO2", "lowestSpO2", "lastSevenDaysAvgSpO2", "avgSleepSpO2"},
        "spO2HourlyAverages", "spO2HourlyAveragesDescriptorList", "spo2level",
    ),
}  # fmt: skip
INTRADAY_METRICS = tuple(_INTRADAY)


def _columns(descriptors: Any) -> dict[str, int]:
    """Column name (lowercase) -> position. Garmin names both keys differently in each metric."""
    columns = {}
    for item in descriptors or []:
        name = next((v for k, v in item.items() if k.lower().endswith("key")), None)
        index = next((v for k, v in item.items() if k.lower().endswith("index")), None)
        if name is not None and index is not None:
            columns[str(name).lower()] = index
    return columns


def _local_time(value: Any) -> datetime | None:
    """A reading's timestamp (epoch milliseconds, or ISO text in UTC) in Spanish time."""
    try:
        if isinstance(value, (int, float)):
            moment = datetime.fromtimestamp(value / 1000, timezone.utc)
        else:
            moment = datetime.fromisoformat(value)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return moment.astimezone(OWNER_TIMEZONE)


def _by_hour(
    rows: Any, columns: dict[str, int], value_name: str, day: date
) -> list[dict[str, Any]] | None:
    """Minimum, average and maximum per hour of the day. None if the format is unknown."""
    time_at, value_at = columns.get("timestamp"), columns.get(value_name)
    if time_at is None or value_at is None:
        return None
    hours: dict[int, list[float]] = {}
    for row in rows or []:
        if len(row) <= max(time_at, value_at):
            continue
        moment, value = _local_time(row[time_at]), row[value_at]
        # Zero and negative values are Garmin's way of saying "no reading".
        if moment and moment.date() == day and isinstance(value, (int, float)) and value > 0:
            hours.setdefault(moment.hour, []).append(value)
    return [
        {
            "hour": f"{hour:02d}:00",
            "min": min(values),
            "avg": round(sum(values) / len(values), 1),
            "max": max(values),
        }
        for hour, values in sorted(hours.items())
    ]


async def get_intraday(
    service: GarminService, day: str, metrics: list[str] | None = None
) -> dict[str, Any]:
    parsed = _parse_date(day, "date")
    d = parsed.isoformat()
    selected = metrics or list(INTRADAY_METRICS)
    unknown = [m for m in selected if m not in _INTRADAY]
    if unknown:
        raise ValueError(f"Invalid metrics: {unknown}. Options: {list(INTRADAY_METRICS)}.")
    calls = {}
    for metric in selected:
        method, arguments = _INTRADAY[metric][:2]
        args, kwargs = arguments(d)
        calls[metric] = service.call(method, *args, **kwargs)
    raw, warnings = await _sections(calls)
    data: dict[str, Any] = {}
    hourly: dict[str, Any] = {}
    for metric, value in raw.items():
        _, _, fields, rows, descriptors, value_name = _INTRADAY[metric]
        if isinstance(value, list):  # Body Battery comes as a list of days
            value = value[0] if value else None
        if not value:
            warnings.append(f"{metric}: Garmin returned no data for {d}.")
            continue
        data[metric] = {k: v for k, v in _pick(value, fields).items() if k in fields}
        if not value.get(rows):
            warnings.append(f"{metric}: no readings on {d}.")
            continue
        hours = _by_hour(value[rows], _columns(value.get(descriptors)), value_name, parsed)
        if hours is None:
            warnings.append(f"{metric}: Garmin sent the readings in an unknown format.")
            continue
        if metric == "body_battery":
            # Only the extremes of each hour are known: their mean is not the average.
            hours = [{k: v for k, v in h.items() if k != "avg"} for h in hours]
        hourly[metric] = hours
        if len(hours) < 24:
            warnings.append(f"{metric}: readings in only {len(hours)} of the 24 hours of {d}.")
    return _envelope(data, warnings, own_calculations={"by_hour": hourly} if hourly else None)


# --- get_health_snapshots -------------------------------------------------------

# "notes" is free text: left out on purpose, like in the menstrual cycle.
SNAPSHOT_FIELDS = (
    "calendarDate", "activityName", "wellnessActivityType", "startTimestampLocal",
    "endTimestampLocal", "summaryTypeDataList", "timeInZoneList",
)  # fmt: skip


async def get_health_snapshots(
    service: GarminService, start_date: str, end_date: str
) -> dict[str, Any]:
    start, end, _ = _parse_range(start_date, end_date)
    raw = await service.call("get_wellness_activity_summaries", start.isoformat(), end.isoformat())
    snapshots = [
        {k: s[k] for k in SNAPSHOT_FIELDS if k in s} for s in _clean(raw or []) if isinstance(s, dict)
    ]
    warnings = [] if snapshots else ["No health snapshots between these dates."]
    return _envelope({"snapshots": snapshots}, warnings)
