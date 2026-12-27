"""Tests for get_fitness_metrics and get_training_summary. Every value is invented."""

import asyncio

import pytest

from garmin_mcp import server, tools
from garmin_mcp.garmin import GarminError


def run(coro):
    return asyncio.run(coro)


def activity(id_, day, type_key="running", **fields):
    return {
        "activityId": id_, "startTimeLocal": f"{day} 10:00:00",
        "activityType": {"typeKey": type_key}, **fields,
    }


class FakeGarmin:
    """Answers searches like Garmin: filters by date and paginates, newest first.

    `max_page` simulates a server that returns fewer results than requested.
    """

    def __init__(self, activities=(), max_page=100, responses=None):
        self.activities = sorted(activities, key=lambda a: a["startTimeLocal"], reverse=True)
        self.max_page = max_page
        self.responses = responses or {}
        self.searches = []

    async def call(self, method, *args, params=None):
        if method != "get":
            result = self.responses[method]
            if isinstance(result, Exception):
                raise result
            return result
        self.searches.append(params)
        found = [
            a for a in self.activities
            if params["startDate"] <= a["startTimeLocal"][:10] <= params["endDate"]
        ]
        return found[params["start"]:][: min(params["limit"], self.max_page)]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(tools, "_today", lambda: tools.date(2026, 3, 19))  # a Thursday


# --- get_training_summary -------------------------------------------------------


def test_totals_by_period_and_type():
    service = FakeGarmin([
        activity(1, "2026-03-02", distance=5000.04, duration=1800.0, calories=300),
        activity(2, "2026-03-04", distance=7000.0, duration=2400.0, calories=400),
        activity(3, "2026-03-08", "walking", distance=3000.0, duration=2000.0, calories=100),
    ])
    result = run(tools.get_training_summary(service, "2026-03-02", "2026-03-08"))
    period = result["own_calculations"]["period"]

    assert result["garmin_data"] is None  # nothing here is a figure given by Garmin
    assert period["activities"] == 3
    assert period["distance_meters"] == 15000.0
    assert period["calories"] == 800
    assert period["by_type"] == {
        "running": {"activities": 2, "distance_meters": 12000.0, "duration_seconds": 4200.0},
        "walking": {"activities": 1, "distance_meters": 3000.0, "duration_seconds": 2000.0},
    }
    assert "compared_period" not in result["own_calculations"]


def test_weeks_run_monday_to_sunday_and_include_empty_ones():
    service = FakeGarmin([
        activity(1, "2026-03-01", distance=1000),  # Sunday
        activity(2, "2026-03-02", distance=2000),  # Monday: next week
        activity(3, "2026-03-17", distance=4000),
    ])
    result = run(tools.get_training_summary(service, "2026-02-26", "2026-03-22"))
    weeks = result["own_calculations"]["weeks"]

    assert [(w["from"], w["to"], w["full_week"], w["distance_meters"]) for w in weeks] == [
        ("2026-02-26", "2026-03-01", False, 1000),  # cut by the range
        ("2026-03-02", "2026-03-08", True, 2000),
        ("2026-03-09", "2026-03-15", True, 0),  # no activities: a real zero
        ("2026-03-16", "2026-03-22", False, 4000),  # not over yet
    ]
    assert any("not final" in w for w in result["warnings"])


def test_unreported_training_load_is_null_not_zero():
    service = FakeGarmin([activity(1, "2026-03-02", distance=1000)])
    result = run(tools.get_training_summary(service, "2026-03-02", "2026-03-08"))
    assert result["own_calculations"]["period"]["training_load"] is None
    assert any("0 of 1" in w for w in result["warnings"])


@pytest.mark.parametrize("max_page", [100, 99, 30])
def test_reads_every_page_even_if_garmin_returns_short_ones(max_page):
    service = FakeGarmin(
        [activity(i, "2026-03-02", distance=10) for i in range(250)], max_page=max_page
    )
    period = run(tools.get_training_summary(service, "2026-03-02", "2026-03-08"))
    assert period["own_calculations"]["period"]["activities"] == 250


def test_warns_when_there_are_too_many_pages(monkeypatch):
    monkeypatch.setattr(tools, "_SUMMARY_MAX_PAGES", 1)
    service = FakeGarmin([activity(1, "2026-03-02")])
    result = run(tools.get_training_summary(service, "2026-03-02", "2026-03-08"))
    assert any("partial" in w for w in result["warnings"])


def test_compares_with_an_earlier_period_of_the_same_length():
    service = FakeGarmin([
        activity(1, "2026-03-16", distance=6000, duration=100),
        activity(2, "2026-03-09", distance=4000, duration=100),
        activity(3, "2026-03-14", distance=9000, duration=100),  # Saturday: outside Mon-Wed
    ])
    own = run(tools.get_training_summary(
        service, "2026-03-16", "2026-03-18", "running", compare_from="2026-03-09"
    ))["own_calculations"]

    assert (own["compared_period"]["from"], own["compared_period"]["to"]) == ("2026-03-09", "2026-03-11")
    assert own["change"]["distance_meters"] == {"difference": 2000, "percent": 50.0}
    assert own["change"]["training_load"] is None
    assert all(s["activityType"] == "running" for s in service.searches)


def test_change_from_zero_has_no_percentage():
    service = FakeGarmin([activity(1, "2026-03-09", distance=4000)])
    own = run(tools.get_training_summary(
        service, "2026-03-09", "2026-03-15", compare_from="2026-03-02"
    ))["own_calculations"]
    assert own["change"]["distance_meters"] == {"difference": 4000, "percent": None}


@pytest.mark.parametrize("start,end,compare_from", [
    ("2026-03-09", "2026-03-15", "2026-03-05"),  # overlaps
    ("2026-03-09", "2026-03-15", "last week"),
    ("2024-01-01", "2026-03-15", None),  # too long
])
def test_invalid_periods_are_rejected_before_calling_garmin(start, end, compare_from):
    service = FakeGarmin()
    with pytest.raises(ValueError):
        run(tools.get_training_summary(service, start, end, compare_from=compare_from))
    assert service.searches == []


# --- get_fitness_metrics --------------------------------------------------------

VO2 = [{"generic": {"calendarDate": "2026-03-02", "vo2MaxValue": 40.0}, "cycling": None}]
ZONES = [{"sport": "DEFAULT", "zone1Floor": 100, "zone5Floor": 180}]


def test_fitness_metrics_returns_the_three_sections():
    service = FakeGarmin(responses={
        "get_daily_vo2_max": VO2, "get_fitness_age": [{"fitnessAge": 30.0}], "get_heart_rate_zones": ZONES,
    })
    result = run(tools.get_fitness_metrics(service, "2026-03-01", "2026-03-10"))
    assert result["garmin_data"] == {
        "vo2_max": [{"generic": {"calendarDate": "2026-03-02", "vo2MaxValue": 40.0}}],
        "fitness_age": [{"fitnessAge": 30.0}],
        "heart_rate_zones": ZONES,
    }
    assert result["own_calculations"] is None and result["warnings"] == []


def test_fitness_metrics_warns_about_empty_and_failing_sections():
    service = FakeGarmin(responses={
        "get_daily_vo2_max": [], "get_fitness_age": GarminError("down"), "get_heart_rate_zones": ZONES,
    })
    result = run(tools.get_fitness_metrics(service, "2026-03-01", "2026-03-10"))
    assert set(result["garmin_data"]) == {"heart_rate_zones"}
    assert sorted(w.split(":")[0] for w in result["warnings"]) == ["fitness_age", "vo2_max"]


# --- through MCP ----------------------------------------------------------------


def test_new_tools_work_through_mcp(monkeypatch):
    service = FakeGarmin([activity(1, "2026-03-02", distance=1000)], responses={
        "get_daily_vo2_max": VO2, "get_fitness_age": [], "get_heart_rate_zones": ZONES,
    })
    monkeypatch.setattr(server, "get_service", lambda: service)
    mcp = server.create_mcp_server()
    dates = {"start_date": "2026-03-02", "end_date": "2026-03-08"}

    assert not run(mcp.call_tool("get_fitness_metrics", dates)).is_error
    assert not run(mcp.call_tool("get_training_summary", dates)).is_error
    listed = run(mcp.call_tool("list_activities", {**dates, "sort_by": "distance", "min_distance": 500}))
    assert not listed.is_error
    assert service.searches[-1]["sortBy"] == "distance" and service.searches[-1]["minDistance"] == 500
