"""MCP server: exposes the functions in `tools.py` as tools.

SDK note: in `mcp` 2.x the `FastMCP` class is called `MCPServer` (same idea:
you decorate a function and the SDK builds the schema from the type hints and
the docstring).

The docstrings are what the assistant reads to decide which tool to use, so
they describe when to use each one and the format of its parameters.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import tools
from .config import load_settings
from .garmin import GarminError, GarminService
from .icons import server_icons

logger = logging.getLogger("garmin_mcp")

# Every tool is read-only and queries an external service. MCP clients use
# these hints to, for example, skip confirmation prompts.
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)

INSTRUCTIONS = (
    "Personal Garmin Connect data, read-only. Every response separates "
    "'garmin_data' (values exactly as Garmin reports them) from 'own_calculations' "
    "(computed by this connector); either is null when there is none. Never present an own "
    "calculation as if it were Garmin data. Dates use the YYYY-MM-DD format."
)


@lru_cache(maxsize=1)
def get_service() -> GarminService:
    """Created on first use, not at import time, so tests do not need a key."""
    settings = load_settings()
    return GarminService(settings.garmin_api_key, cache_ttl_seconds=settings.cache_ttl_seconds)


async def _run(name: str, call: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    """Run a tool and log ONLY its name, outcome and duration.

    Neither arguments nor responses go to the log: they hold dates, IDs and health data.
    """
    started = time.monotonic()
    outcome = "ok"
    try:
        return await call()
    except (GarminError, ValueError) as exc:
        outcome = type(exc).__name__
        # ToolError reaches the assistant as a readable tool error.
        raise ToolError(str(exc)) from None
    except Exception as exc:
        outcome = type(exc).__name__
        raise ToolError("Internal connector error.") from None
    finally:
        logger.info("tool=%s outcome=%s ms=%d", name, outcome, (time.monotonic() - started) * 1000)


def create_mcp_server(**auth_options: Any) -> MCPServer:
    """Build the MCP server and register its tools.

    `auth_options` are passed straight to MCPServer (`auth=` and
    `auth_server_provider=`); with none, the server has no authorization.
    """
    mcp = MCPServer(
        "garmin",
        title="Garmin (personal)",
        instructions=INSTRUCTIONS,
        icons=server_icons(),
        # The tool list never changes, so there is nothing to subscribe to. Left
        # on, each subscriptions/listen stream stays open until the hosting
        # platform kills the request on its time limit.
        subscriptions=False,
        **auth_options,
    )

    @mcp.tool(title="List activities", annotations=READ_ONLY)
    async def list_activities(
        start_date: str,
        end_date: str,
        activity_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
        activity_subtype: str | None = None,
        event_type: str | None = None,
        text: str | None = None,
        min_distance: int | None = None,
        max_distance: int | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
        sort_by: Literal["name", "distance", "duration"] | None = None,
        ascending: bool = False,
    ) -> dict[str, Any]:
        """List the activities recorded between two dates (both included, YYYY-MM-DD).

        activity_type filters by Garmin "parent" type (for example "running") and
        activity_subtype by subtype (for example "trail_running" or "treadmill_running"). If
        you do not know the exact key for a sport, list without a filter and look at the
        activityType field of the results. event_type filters by purpose: "race", "training",
        "recreation"... text searches activity names and descriptions.

        Results come newest first. For "my longest run", use sort_by="distance" with limit=1
        instead of listing everything; ascending=true reverses the order.

        Garmin units, also for the filters: distance in meters, durations in seconds, speed in
        meters per second. Use offset to paginate. To add up activities, use
        get_training_summary.
        """
        return await _run(
            "list_activities",
            lambda: tools.list_activities(
                get_service(), start_date, end_date, activity_type, limit, offset,
                activity_subtype=activity_subtype, event_type=event_type, text=text,
                min_distance=min_distance, max_distance=max_distance,
                min_duration=min_duration, max_duration=max_duration,
                sort_by=sort_by, ascending=ascending,
            ),
        )


    @mcp.tool(title="Activity details", annotations=READ_ONLY)
    async def get_activity(activity_id: int, include_workouts: bool = False) -> dict[str, Any]:
        """Return the details of one activity: summary, metadata, measurements and splits.

        The activity_id comes from list_activities. include_workouts adds the workouts
        performed during the activity. Exact coordinates are removed on purpose. The splits
        are aggregated by type: for each lap or strength set, use get_activity_laps.
        """
        return await _run(
            "get_activity", lambda: tools.get_activity(get_service(), activity_id, include_workouts)
        )


    @mcp.tool(title="Laps and sets of an activity", annotations=READ_ONLY)
    async def get_activity_laps(activity_id: int) -> dict[str, Any]:
        """Each lap of one activity, its strength sets and the time in each zone, read from
        the original file recorded by the watch.

        Use it for the pace of each lap or interval, how heart rate evolved, or the
        repetitions and weight of a strength session. The activity_id comes from
        list_activities. It does not work for activities added by hand.

        garmin_data: laps in order (distance in meters, times in seconds, speed in m/s, start
        in UTC; running cadence counts ONE foot, so double it for steps per minute; step length
        and vertical oscillation in millimeters), sets, and
        time_in_zones: seconds in each heart rate zone, with the upper limit of each zone. If
        the list of times has one more value than the list of limits, the first or last one is
        time outside the zones. These are the limits the watch used that day: they can differ
        from the current ones in get_fitness_metrics.

        sets, in order: weight in kilograms, duration in seconds, and exercises with their
        category and name. A weight of 0 or missing may mean body weight or a weight that was
        not entered: do not assume which. If a session is a single long set with no
        repetitions, the sets were not recorded one by one on the watch.

        own_calculations: lap_pace_per_km ("m:ss", same order as laps) and heart_rate_drift,
        the percentage of speed per heartbeat lost in the second half (positive = heart rate
        rose for the same pace). Drift only means something in steady efforts: not with
        intervals, hills, or a long warm-up or cool-down.
        """
        return await _run(
            "get_activity_laps", lambda: tools.get_activity_laps(get_service(), activity_id)
        )


    @mcp.tool(title="Health for one day", annotations=READ_ONLY)
    async def get_daily_health(date: str, include_hrv_readings: bool = False) -> dict[str, Any]:
        """Health data for one day (YYYY-MM-DD): daily summary (steps, calories, resting
        heart rate, stress, Body Battery), that night's sleep and HRV.

        If one section fails, the others are still returned and the failure is listed in
        'warnings'. Timestamps whose name ends in "Local" are already local time: do not convert
        them again. include_hrv_readings adds the 5-minute HRV readings (a lot of volume).
        """
        return await _run(
            "get_daily_health", lambda: tools.get_daily_health(get_service(), date, include_hrv_readings)
        )


    @mcp.tool(title="Health over a date range", annotations=READ_ONLY)
    async def get_health_range(
        start_date: str, end_date: str, metrics: list[str] | None = None
    ) -> dict[str, Any]:
        """Daily health summaries between two dates (both included), to look at trends.

        metrics: a list with "daily_summary" (max 365 days), "sleep" (max 31 days),
        "hrv" and/or "hydration" (max 31 days, only if water intake is logged). If omitted, the
        first three are requested, and then the range cannot exceed 31 days.

        Each day is trimmed to the values useful for trends: daily_summary keeps steps,
        floors, calories, heart rate, stress, Body Battery, intensity minutes, SpO2 and
        respiration; sleep keeps durations by stage, awakenings, heart rate, SpO2,
        respiration, stress and the overall sleep score; hrv is returned in full. Values
        are Garmin's, unchanged. For every field of one day, use get_daily_health.
        """
        return await _run(
            "get_health_range", lambda: tools.get_health_range(get_service(), start_date, end_date, metrics)
        )

    @mcp.tool(title="Menstrual cycle for one day", annotations=READ_ONLY)
    async def get_menstrual_cycle(date: str) -> dict[str, Any]:
        """Menstrual cycle data for one date (YYYY-MM-DD), as recorded and predicted by Garmin.

        Use it to answer questions about a specific date: the cycle phase, the day within
        the cycle, and Garmin's predictions (cycle length, ovulation date, fertile window,
        days until the next phase). The date may be in the past or the future.

        It covers ONE date per call. To look at several days, call it once per day.

        Returns two sections: 'summary' (the cycle that contains the date) and 'day_view'
        (what was logged on that date plus the summary for that day). The phase is given
        as a numeric id (currentPhase) whose meaning Garmin does not document: do not
        guess a phase name from the number. If cycle tracking is not set up in Garmin
        Connect, the sections are missing and 'warnings' explains why.

        Free-text notes and sexual activity fields are removed on purpose and are never
        returned: their absence does not mean nothing was logged.
        """
        return await _run("get_menstrual_cycle", lambda: tools.get_menstrual_cycle(get_service(), date))

    @mcp.tool(title="Fitness metrics", annotations=READ_ONLY)
    async def get_fitness_metrics(start_date: str, end_date: str) -> dict[str, Any]:
        """Fitness level: VO2 max, fitness age and heart rate zones.

        Use it for questions about fitness progress, and to judge how hard an activity was
        by comparing its heart rate with the zones.

        vo2_max: values between the two dates (both included, YYYY-MM-DD), by sport.
        fitness_age: the latest one known on end_date, with the components behind it.
        heart_rate_zones: lower limit of each zone in beats per minute, by sport ("DEFAULT"
        applies to sports without their own). They are the current ones, whatever the dates,
        and may be Garmin's defaults if they were never customized.
        """
        return await _run(
            "get_fitness_metrics", lambda: tools.get_fitness_metrics(get_service(), start_date, end_date)
        )

    @mcp.tool(title="Training summary", annotations=READ_ONLY)
    async def get_training_summary(
        start_date: str,
        end_date: str,
        activity_type: str | None = None,
        compare_from: str | None = None,
    ) -> dict[str, Any]:
        """Training totals between two dates (both included, YYYY-MM-DD, max 366 days), for the
        whole period and per week (Monday to Sunday), optionally compared with another period.

        Use it instead of adding up list_activities yourself. Totals: number of activities,
        distance, duration, elevation gain, calories, intensity minutes and training load,
        also split by activity type. The general distance mixes sports (walks and runs, for
        example): for one sport use by_type, or activity_type with a "parent" type such as
        "running", which includes its subtypes.

        compare_from: first day of an earlier period of the SAME length to compare with. For
        "this week against last week", start on Monday and pass the previous Monday, so the
        same weekdays are compared.

        These are own calculations of this connector from Garmin's activities, not figures
        given by Garmin. They count recorded activities only, not the rest of the day. A null
        total means Garmin did not report that value, not zero. full_week is false when the
        week is cut by the range or not over yet: do not compare it with full weeks.
        """
        return await _run(
            "get_training_summary",
            lambda: tools.get_training_summary(
                get_service(), start_date, end_date, activity_type, compare_from
            ),
        )

    @mcp.tool(title="Weight and body composition", annotations=READ_ONLY)
    async def get_body_composition(start_date: str, end_date: str) -> dict[str, Any]:
        """Weight, body composition (body fat, water, muscle and bone mass, BMI) and weight
        goals between two dates (both included, YYYY-MM-DD, max 364 days).

        Each day with measurements gives the latest one, plus Garmin's average for the range
        and the closest measurements before and after it. Weights and goals are in grams (the
        real API sends grams, although Garmin documents kilograms). Composition values only exist with a compatible scale or if typed by hand.
        """
        return await _run(
            "get_body_composition", lambda: tools.get_body_composition(get_service(), start_date, end_date)
        )

    @mcp.tool(title="Food and water for one day", annotations=READ_ONLY)
    async def get_nutrition(date: str) -> dict[str, Any]:
        """Food and water logged on one day (YYYY-MM-DD): daily totals and goals, each meal
        with its foods, and water intake in milliliters.

        Calories in kcal, macronutrients in grams, sodium in milligrams. servingQty is how many
        servings were eaten. It only holds what the user logged: a day without entries, or with
        few, does not mean little was eaten. For water over several days, use get_health_range
        with metrics=["hydration"]; calories burned are in get_daily_health.
        """
        return await _run("get_nutrition", lambda: tools.get_nutrition(get_service(), date))

    @mcp.tool(title="One day hour by hour", annotations=READ_ONLY)
    async def get_intraday(
        date: str, metrics: list[Literal["heart_rate", "body_battery", "spo2"]] | None = None
    ) -> dict[str, Any]:
        """How heart rate, Body Battery and blood oxygen (SpO2) changed during one day
        (YYYY-MM-DD). If metrics is omitted, all three are requested.

        Use it for "when" questions: at what time heart rate went up, or what drained the Body
        Battery. For the figures of the whole day, get_daily_health is enough.

        garmin_data: the day's summary and, for Body Battery, the events that changed it
        (sleep, activities, stress; start times in UTC). own_calculations.by_hour: minimum,
        average and maximum per hour (no average for Body Battery), computed from Garmin's
        readings, in Spanish time. Hours without readings are missing, and 'warnings' says so. SpO2 readings are already hourly averages.
        """
        return await _run("get_intraday", lambda: tools.get_intraday(get_service(), date, metrics))

    @mcp.tool(title="Health snapshots", annotations=READ_ONLY)
    async def get_health_snapshots(start_date: str, end_date: str) -> dict[str, Any]:
        """Health monitoring sessions the user started on the watch between two dates (both
        included, YYYY-MM-DD): minimum, maximum and average of heart rate, stress, respiration,
        SpO2 and HRV during each one.

        They are short measurements at rest, not workouts (see list_activities) nor the
        all-day values (see get_daily_health). Free-text notes are removed on purpose.
        """
        return await _run(
            "get_health_snapshots", lambda: tools.get_health_snapshots(get_service(), start_date, end_date)
        )

    return mcp
