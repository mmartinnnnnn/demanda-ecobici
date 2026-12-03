from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

import httpx
import pytest

from ecobici.ingest.gbfs_client import GBFSClient, GBFSError

SECRET = "super-secreto-123"

STATUS_PAYLOAD = {
    "last_updated": 1764781200,
    "ttl": 30,
    "data": {
        "stations": [
            {
                "station_id": 2,
                "num_bikes_available": 7,
                "num_bikes_disabled": 1,
                "num_docks_available": 12,
                "num_docks_disabled": 0,
                "last_reported": 1764781150,
                "is_installed": 1,
                "is_renting": 1,
                "is_returning": 0,
                "status": "IN_SERVICE",
                "campo_extra": "se ignora",
            },
            # Fila rota: num_bikes_available negativo. Se descarta sin cortar la corrida.
            {"station_id": "3", "num_bikes_available": -1, "last_reported": 1764781150},
        ]
    },
}

INFO_PAYLOAD = {
    "last_updated": 1764781200,
    "ttl": 3600,
    "data": {
        "stations": [
            {
                "station_id": "2",
                "name": "002 - Retiro I",
                "lat": -34.592,
                "lon": -58.3747,
                "capacity": 20,
                "address": "Av. Dr. José María Ramos Mejía 1300",
                "post_code": 11111,
                "groups": ["RETIRO"],
            }
        ]
    },
}


def make_client(handler, **kw) -> GBFSClient:
    return GBFSClient(
        "https://example.test/ecobici/gbfs",
        "mi-id",
        SECRET,
        transport=httpx.MockTransport(handler),
        backoff_s=0,
        **kw,
    )


def json_response(payload, status=200):
    return httpx.Response(status, content=json.dumps(payload))


def test_station_status_parses_and_sends_credentials():
    seen = {}

    def handler(request: httpx.Request):
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return json_response(STATUS_PAYLOAD)

    with make_client(handler) as client:
        feed_ts, stations = client.station_status()

    assert seen["path"] == "/ecobici/gbfs/stationStatus"
    assert seen["params"] == {"client_id": "mi-id", "client_secret": SECRET}
    assert feed_ts == datetime.fromtimestamp(1764781200, tz=UTC)
    assert len(stations) == 1
    s = stations[0]
    assert s.station_id == "2"
    assert s.num_bikes_available == 7
    assert s.is_installed is True and s.is_returning is False
    assert s.last_reported.tzinfo is not None


def test_station_information_parses():
    with make_client(lambda r: json_response(INFO_PAYLOAD)) as client:
        _, stations = client.station_information()
    assert stations[0].post_code == "11111"
    assert stations[0].capacity == 20


def test_retries_on_5xx_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return json_response(STATUS_PAYLOAD)

    with make_client(handler, max_attempts=3) as client:
        _, stations = client.station_status()
    assert calls["n"] == 3
    assert stations


def test_auth_error_is_not_retried_and_hides_secret():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(401)

    with make_client(handler) as client, pytest.raises(GBFSError) as exc:
        client.station_status()
    assert calls["n"] == 1
    assert SECRET not in str(exc.value)
    assert "BA_CLIENT_ID" in str(exc.value)


def test_network_error_does_not_leak_secret(caplog):
    def handler(request):
        raise httpx.ConnectError(f"no se pudo conectar a {request.url}")

    caplog.set_level(logging.DEBUG)
    with make_client(handler, max_attempts=2) as client, pytest.raises(GBFSError) as exc:
        client.station_status()
    assert SECRET not in str(exc.value)
    assert exc.value.__cause__ is None
    assert SECRET not in caplog.text


def test_unexpected_format_raises():
    with make_client(lambda r: json_response({"foo": 1})) as client, pytest.raises(GBFSError):
        client.station_status()


def test_all_rows_invalid_raises():
    payload = {"last_updated": 1, "data": {"stations": [{"station_id": "1"}]}}
    with make_client(lambda r: json_response(payload)) as client, pytest.raises(GBFSError):
        client.station_status()
