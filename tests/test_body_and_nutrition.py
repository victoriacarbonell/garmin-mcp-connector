"""Tests for weight, nutrition, intraday and snapshot tools. Every value is invented."""

import asyncio
from datetime import datetime, timezone

import pytest

from garmin_mcp import server, tools
from garmin_mcp.garmin import GarminError


def run(coro):
    return asyncio.run(coro)


class FakeService:
    def __init__(self, **responses):
        self.responses = responses
        self.calls = []

    async def call(self, method, *args, **kwargs):
        self.calls.append((method, args, kwargs))
        result = self.responses.get(method)
        if isinstance(result, Exception):
            raise result
        return result


def ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


# --- get_body_composition -------------------------------------------------------


def test_body_composition_keeps_the_latest_measurement_of_each_day():
    weight = {"weight": 60000.0, "bmi": 21.0, "bodyFat": None, "timestampGMT": 1}
    service = FakeService(
        get_weight_measurements={
            "dailyWeightSummaries": [{
                "summaryDate": "2026-01-15", "numOfWeightEntries": 2, "minWeight": 60000.0,
                "maxWeight": 60500.0, "latestWeight": weight, "allWeightMetrics": [weight, weight],
            }],
            "totalAverage": {"from": 1, "until": 2, "weight": 60250.0},
        },
        get_effective_weight_goals={"userGoals": [{"goalValue": 59000.0}], "userGoalRanges": []},
    )
    result = run(tools.get_body_composition(service, "2026-01-01", "2026-01-31"))
    assert result["garmin_data"] == {
        "weight": {
            "dailyWeightSummaries": [{
                "summaryDate": "2026-01-15", "numOfWeightEntries": 2, "minWeight": 60000.0,
                "maxWeight": 60500.0, "latestWeight": {"weight": 60000.0, "bmi": 21.0},
            }],
            "totalAverage": {"weight": 60250.0},
        },
        "goals": {"userGoals": [{"goalValue": 59000.0}], "userGoalRanges": []},
    }
    assert result["warnings"] == []


@pytest.mark.parametrize("empty", [None, {}, {"dailyWeightSummaries": []}])
def test_body_composition_without_measurements_warns(empty):
    service = FakeService(get_weight_measurements=empty)
    result = run(tools.get_body_composition(service, "2026-01-01", "2026-01-31"))
    assert any("no measurements" in w for w in result["warnings"])


def test_body_composition_enforces_the_documented_limit():
    service = FakeService()
    with pytest.raises(ValueError, match="364"):
        run(tools.get_body_composition(service, "2025-01-01", "2025-12-31"))
    assert service.calls == []


# --- get_nutrition --------------------------------------------------------------


def test_nutrition_keeps_foods_without_images_or_ids():
    service = FakeService(
        get_daily_food_logs={
            "dailyNutritionContent": {"calories": 500, "protein": 20.0},
            "dailyNutritionGoals": {"calories": 2000},
            "loggedFoodsWithServingSizes": [{"foodImages": [{"imageUrl": "https://x"}]}],
            "mealDetails": [{
                "meal": {"mealId": 1, "mealName": "Breakfast"},
                "mealNutritionContent": {"calories": 500},
                "loggedFoods": [{
                    "logId": "abc", "servingQty": 2.0, "foodImages": [{"imageUrl": "https://x"}],
                    "foodMetaData": {"foodName": "Oats", "foodId": "9", "foodImageUrl": "https://x"},
                    "nutritionContent": {"servingId": "1", "servingUnit": "g", "calories": 250},
                }],
            }],
        },
        get_daily_hydration=[{"calendarDate": "2026-01-15", "valueInML": 1500.0, "goalInML": 2000.0}],
    )
    result = run(tools.get_nutrition(service, "2026-01-15"))
    assert result["garmin_data"]["food"] == {
        "dailyNutritionContent": {"calories": 500, "protein": 20.0},
        "dailyNutritionGoals": {"calories": 2000},
        "mealDetails": [{
            "meal": {"mealName": "Breakfast"},
            "mealNutritionContent": {"calories": 500},
            "loggedFoods": [{
                "servingQty": 2.0, "foodMetaData": {"foodName": "Oats"},
                "nutritionContent": {"servingUnit": "g", "calories": 250},
            }],
        }],
    }
    assert result["garmin_data"]["hydration"][0]["valueInML"] == 1500.0
    assert result["warnings"] == []


def test_nutrition_nothing_logged_is_not_reported_as_zero_intake():
    service = FakeService(
        get_daily_food_logs={"mealDetails": [{"meal": {"mealName": "Lunch"}}]},
        get_daily_hydration=[{"calendarDate": "2026-01-15", "goalInML": 2000.0}],
    )
    warnings = run(tools.get_nutrition(service, "2026-01-15"))["warnings"]
    assert [w.split(":")[0] for w in warnings] == ["food", "hydration"]


def test_nutrition_http_500_means_no_food_log_not_an_error():
    service = FakeService(
        get_daily_food_logs=GarminError("Garmin returned HTTP 500 for GET /food.", status_code=500),
        get_daily_hydration=[{"valueInML": 1500.0}],
    )
    result = run(tools.get_nutrition(service, "2026-01-15"))
    assert set(result["garmin_data"]) == {"hydration"}
    [warning] = result["warnings"]
    assert "no food log" in warning and "HTTP" not in warning


def test_nutrition_other_food_errors_are_still_reported():
    service = FakeService(
        get_daily_food_logs=GarminError("Garmin returned HTTP 429 for GET /food.", status_code=429),
        get_daily_hydration=[{"valueInML": 1500.0}],
    )
    [warning] = run(tools.get_nutrition(service, "2026-01-15"))["warnings"]
    assert "HTTP 429" in warning


def test_health_range_returns_hydration_only_on_request():
    service = FakeService(get_daily_hydration=[{"calendarDate": "2026-01-15", "valueInML": 1500.0}])
    run(tools.get_health_range(service, "2026-01-15", "2026-01-16"))
    assert "get_daily_hydration" not in [c[0] for c in service.calls]
    result = run(tools.get_health_range(service, "2026-01-15", "2026-01-16", ["hydration"]))
    assert result["garmin_data"]["hydration"] == [{"calendarDate": "2026-01-15", "valueInML": 1500.0}]


# --- get_intraday ---------------------------------------------------------------

HEART_RATE = {
    "userProfilePK": 99, "minHeartRate": 50, "maxHeartRate": 120, "restingHeartRate": 55,
    # Columns in an unusual order: the descriptors decide, not the position.
    "heartRateValueDescriptors": [{"index": 1, "key": "timestamp"}, {"index": 0, "key": "heartrate"}],
    "heartRateValues": [
        [60, ms("2026-01-14T23:10:00")],  # 00:10 in Spain: belongs to the 15th
        [70, ms("2026-01-15T08:00:00")],
        [81, ms("2026-01-15T08:30:00")],
        [None, ms("2026-01-15T10:00:00")],
        [99, ms("2026-01-15T23:00:00")],  # midnight of the next day in Spain
    ],
}
BODY_BATTERY = [{
    "date": "2026-01-15", "charged": 60, "drained": 50,
    "bodyBatteryValueDescriptorDTOList": [
        {"bodyBatteryValueDescriptorIndex": 0, "bodyBatteryValueDescriptorKey": "timestamp"},
        {"bodyBatteryValueDescriptorIndex": 1, "bodyBatteryValueDescriptorKey": "bodyBatteryLevel"},
    ],
    "bodyBatteryValuesArray": [
        [ms("2026-01-15T07:00:00"), 80], [ms("2026-01-15T07:20:00"), 74], [ms("2026-01-15T07:30:00"), -1],
    ],
    "bodyBatteryActivityEvent": [{"eventType": "SLEEP", "bodyBatteryImpact": 60, "timezoneOffset": 1}],
}]
SPO2 = {
    "averageSpO2": 96.0, "userProfilePK": 99,
    "spO2HourlyAveragesDescriptorList": [
        {"spo2ValueDescIndex": 0, "spo2ValueDescKey": "timestamp"},
        {"spo2ValueDescIndex": 1, "spo2ValueDescKey": "spo2Level"},
    ],
    "spO2HourlyAverages": [["2026-01-15T02:00:00.0", 95]],
}


def test_intraday_groups_readings_by_spanish_hour():
    service = FakeService(
        get_daily_heart_rate=HEART_RATE, get_daily_body_battery=BODY_BATTERY, get_daily_spo2=SPO2
    )
    result = run(tools.get_intraday(service, "2026-01-15"))
    assert result["garmin_data"] == {
        "heart_rate": {"minHeartRate": 50, "maxHeartRate": 120, "restingHeartRate": 55},
        "body_battery": {
            "charged": 60, "drained": 50,
            "bodyBatteryActivityEvent": [{"eventType": "SLEEP", "bodyBatteryImpact": 60}],
        },
        "spo2": {"averageSpO2": 96.0},
    }
    assert result["own_calculations"]["by_hour"] == {
        "heart_rate": [
            {"hour": "00:00", "min": 60, "avg": 60.0, "max": 60},
            {"hour": "09:00", "min": 70, "avg": 75.5, "max": 81},
        ],
        "body_battery": [{"hour": "08:00", "min": 74, "max": 80}],
        "spo2": [{"hour": "03:00", "min": 95, "avg": 95.0, "max": 95}],
    }
    # Missing hours are never silent.
    assert [w.split(" of the")[0] for w in result["warnings"]] == [
        "heart_rate: readings in only 2", "body_battery: readings in only 1", "spo2: readings in only 1",
    ]
    # Without chunks, Garmin sends only a few Body Battery points.
    assert ("get_daily_body_battery", ("2026-01-15", "2026-01-15"), {"chunks": 24}) in service.calls


def test_intraday_full_day_has_no_warning():
    start = ms("2026-01-14T23:00:00")  # midnight in Spain
    readings = [[60, start + hour * 3_600_000] for hour in range(24)]
    service = FakeService(get_daily_heart_rate={**HEART_RATE, "heartRateValues": readings})
    result = run(tools.get_intraday(service, "2026-01-15", ["heart_rate"]))
    assert len(result["own_calculations"]["by_hour"]["heart_rate"]) == 24
    assert result["warnings"] == []


def test_intraday_warns_instead_of_guessing():
    service = FakeService(
        get_daily_heart_rate={**HEART_RATE, "heartRateValueDescriptors": []},
        get_daily_body_battery=[],
        get_daily_spo2=GarminError("down"),
    )
    result = run(tools.get_intraday(service, "2026-01-15"))
    assert result["own_calculations"] is None
    assert set(result["garmin_data"]) == {"heart_rate"}
    text = " | ".join(result["warnings"])
    assert "unknown format" in text and "body_battery: Garmin returned no data" in text and "spo2: down" in text


def test_intraday_rejects_unknown_metrics():
    with pytest.raises(ValueError, match="Invalid metrics"):
        run(tools.get_intraday(FakeService(), "2026-01-15", ["steps"]))


# --- get_health_snapshots -------------------------------------------------------


def test_snapshots_never_return_notes_or_identifiers():
    service = FakeService(get_wellness_activity_summaries=[{
        "userProfilePk": 99, "calendarDate": {"localDate": "2026-01-15"}, "notes": "private text",
        "wellnessActivityType": "HEALTH_MONITORING", "deviceMetaData": {"deviceId": 123456},
        "summaryTypeDataList": [{"summaryType": "STRESS", "avgValue": 20.0}],
    }])
    result = run(tools.get_health_snapshots(service, "2026-01-01", "2026-01-31"))
    assert result["garmin_data"]["snapshots"] == [{
        "calendarDate": {"localDate": "2026-01-15"}, "wellnessActivityType": "HEALTH_MONITORING",
        "summaryTypeDataList": [{"summaryType": "STRESS", "avgValue": 20.0}],
    }]


def test_no_snapshots_warns():
    result = run(tools.get_health_snapshots(FakeService(), "2026-01-01", "2026-01-31"))
    assert result["garmin_data"] == {"snapshots": []} and result["warnings"]


# --- through MCP ----------------------------------------------------------------


def test_new_tools_work_through_mcp(monkeypatch):
    service = FakeService(get_daily_heart_rate=HEART_RATE)
    monkeypatch.setattr(server, "get_service", lambda: service)
    mcp = server.create_mcp_server()
    dates = {"start_date": "2026-01-01", "end_date": "2026-01-31"}
    for name, arguments in [
        ("get_body_composition", dates),
        ("get_health_snapshots", dates),
        ("get_nutrition", {"date": "2026-01-15"}),
        ("get_intraday", {"date": "2026-01-15", "metrics": ["heart_rate"]}),
    ]:
        assert not run(mcp.call_tool(name, arguments)).is_error, name
