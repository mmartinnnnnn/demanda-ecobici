from __future__ import annotations

import json
from datetime import UTC, date, datetime

import httpx
import pytest

from ecobici.ingest.weather import OpenMeteoClient, WeatherError, parse_hourly

PAYLOAD = {
    "latitude": -34.6,
    "longitude": -58.4,
    "hourly": {
        "time": ["2024-01-01T00:00", "2024-01-01T01:00", "2024-01-01T02:00"],
        "temperature_2m": [24.1, 23.5, None],
        "apparent_temperature": [25.0, 24.2, None],
        "precipitation": [0.0, 1.2, None],
        "relative_humidity_2m": [60, 70, None],
        "wind_speed_10m": [12.3, 10.0, None],
        "weather_code": [1, 61, None],
    },
}


def test_parse_hourly_drops_null_hours_and_uses_utc():
    hours = parse_hourly(PAYLOAD)
    assert len(hours) == 2
    assert hours[0].ts == datetime(2024, 1, 1, 0, 0, tzinfo=UTC)
    assert hours[1].precipitation_mm == 1.2
    assert hours[1].weather_code == 61


def test_parse_hourly_rejects_mismatched_lengths():
    bad = json.loads(json.dumps(PAYLOAD))
    bad["hourly"]["precipitation"] = [0.0]
    with pytest.raises(WeatherError):
        parse_hourly(bad)


def test_parse_hourly_rejects_missing_block():
    with pytest.raises(WeatherError):
        parse_hourly({"error": True})


def test_archive_request_params():
    seen = {}

    def handler(request: httpx.Request):
        seen["host"] = request.url.host
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, content=json.dumps(PAYLOAD))

    with OpenMeteoClient(transport=httpx.MockTransport(handler)) as c:
        hours = c.archive(date(2024, 1, 1), date(2024, 1, 2))
    assert seen["host"] == "archive-api.open-meteo.com"
    p = seen["params"]
    assert p["start_date"] == "2024-01-01" and p["end_date"] == "2024-01-02"
    assert p["timezone"] == "UTC"
    assert "precipitation" in p["hourly"].split(",")
    assert len(hours) == 2


def test_forecast_error_includes_reason():
    def handler(request):
        return httpx.Response(400, content=json.dumps({"error": True, "reason": "bad lat"}))

    with (
        OpenMeteoClient(transport=httpx.MockTransport(handler)) as c,
        pytest.raises(WeatherError, match="bad lat"),
    ):
        c.forecast()


def test_archive_rejects_inverted_range():
    with (
        OpenMeteoClient(transport=httpx.MockTransport(lambda r: None)) as c,
        pytest.raises(ValueError),
    ):
        c.archive(date(2024, 2, 1), date(2024, 1, 1))
