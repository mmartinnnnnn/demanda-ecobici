from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime

import pytest

from ecobici.ingest.trips import (
    BA_TZ,
    LoadStats,
    normalize_station_id,
    open_trips_csv,
    parse_datetime,
    parse_duration_s,
    parse_rows,
    resolve_columns,
)

# Formato estilo 2020: ids numéricos, sin id de recorrido, duración en segundos.
CSV_2020 = """duracion_recorrido,id_estacion_origen,fecha_origen_recorrido,nombre_estacion_origen,fecha_destino_recorrido,id_estacion_destino,nombre_estacion_destino,id_usuario
1142,2,2020-03-02 08:15:00,002 - Retiro I,2020-03-02 08:34:02,14,014 - Pacifico,4584
0,5,2020-03-02 09:00:00,005 - Plaza Italia,2020-03-02 09:00:00,5,005 - Plaza Italia,77
99999999,5,2020-03-02 09:00:00,005 - Plaza Italia,2020-03-02 10:00:00,6,x,78
,,2020-03-02 09:00:00,sin estacion,,,,79
"""

# Formato estilo 2023+: mayúsculas, ids con sufijo BAEcobici, duración con coma de miles,
# columnas de género y modelo, separador punto y coma.
CSV_2024 = """﻿Id_recorrido;duracion_recorrido;fecha_origen_recorrido;id_estacion_origen;fecha_destino_recorrido;id_estacion_destino;id_usuario;modelo_bicicleta;Género
20123BAEcobici;1,320;2024-01-15 18:00:00;2BAEcobici;2024-01-15 18:22:00;14BAEcobici;991BAEcobici;ICONIC;FEMALE
20124BAEcobici;;2024-01-15 18:05:00;14BAEcobici;2024-01-15 18:15:30;2BAEcobici;992BAEcobici;FIT;MALE
20125BAEcobici;600;fecha rota;14BAEcobici;;;993BAEcobici;FIT;OTHER
"""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2", "2"),
        ("002", "2"),
        ("2BAEcobici", "2"),
        ("2.0", "2"),
        (" 14 ", "14"),
        ("", None),
        ("BAEcobici", None),
        (None, None),
    ],
)
def test_normalize_station_id(raw, expected):
    assert normalize_station_id(raw) == expected


def test_parse_datetime_is_local_buenos_aires():
    dt = parse_datetime("2024-01-15 18:00:00")
    assert dt == datetime(2024, 1, 15, 18, 0, tzinfo=BA_TZ)
    assert dt.utcoffset().total_seconds() == -3 * 3600
    assert parse_datetime("15/01/2024 18:00") == datetime(2024, 1, 15, 18, 0, tzinfo=BA_TZ)
    assert parse_datetime("nada") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1142", 1142),
        ("1,320", 1320),
        ("1142.0", 1142),
        ("00:19:02", 1142),
        ("", None),
        ("abc", None),
        ("1:2", None),
    ],
)
def test_parse_duration(raw, expected):
    assert parse_duration_s(raw) == expected


def test_resolve_columns_requires_origin_and_start():
    with pytest.raises(ValueError, match="faltan columnas"):
        resolve_columns(["foo", "bar"])


def _rows(text: str, delimiter: str = ","):
    stats = LoadStats()
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")), delimiter=delimiter)
    return list(parse_rows(reader, stats)), stats


def test_parse_2020_format():
    trips, stats = _rows(CSV_2020)
    assert stats.rows_read == 4
    # Se descartan: duración absurda y fila sin estación de origen.
    assert stats.rows_skipped == 2
    assert [t.origin_station_id for t in trips] == ["2", "5"]
    first = trips[0]
    assert first.duration_s == 1142
    assert first.dest_station_id == "14"
    assert first.trip_id is None
    assert first.user_id == "4584"


def test_parse_2024_format():
    trips, stats = _rows(CSV_2024, delimiter=";")
    assert stats.rows_skipped == 1  # fecha rota
    a, b = trips
    assert (a.trip_id, a.origin_station_id, a.dest_station_id) == ("20123BAEcobici", "2", "14")
    assert a.duration_s == 1320
    assert a.gender == "FEMALE" and a.bike_model == "ICONIC"
    # Sin duración: se calcula con las fechas.
    assert b.duration_s == 630


def test_open_zip_and_sniff_semicolon(tmp_path):
    path = tmp_path / "recorridos-realizados-2024.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("recorridos-realizados-2024.csv", CSV_2024.encode("utf-8"))
    with open_trips_csv(path) as reader:
        trips = list(parse_rows(reader, LoadStats()))
    assert len(trips) == 2


def test_open_plain_csv(tmp_path):
    path = tmp_path / "r.csv"
    path.write_text(CSV_2020, encoding="utf-8")
    with open_trips_csv(path) as reader:
        assert len(list(parse_rows(reader, LoadStats()))) == 2


def test_zip_without_csv_fails(tmp_path):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("leeme.txt", "hola")
    with pytest.raises(ValueError, match="ningún CSV"), open_trips_csv(path):
        pass


# --- Metadata de estaciones y agregado por hora -------------------------------------------

CSV_META = """id_estacion_origen,fecha_origen_recorrido,nombre_estacion_origen,direccion_estacion_origen,lat_estacion_origen,long_estacion_origen,id_estacion_destino,fecha_destino_recorrido,nombre_estacion_destino,lat_estacion_destino,long_estacion_destino,duracion_recorrido
2BAEcobici,2024-01-15 18:05:00,002 - Retiro I,Av. Ramos Mejía 1300,-34.592,-58.3747,14BAEcobici,2024-01-15 18:55:00,014 - Pacifico,-34.577,-58.426,3000
2BAEcobici,2024-01-15 18:40:00,002 - Retiro I,Av. Ramos Mejía 1300,0,0,14BAEcobici,2024-01-15 19:10:00,014 - Pacifico,-34.577,-58.426,1800
14BAEcobici,2024-01-15 18:20:00,014 - Pacifico,,-34.577,-58.426,2BAEcobici,2024-01-15 18:30:00,002 - Retiro I,-34.592,-58.3747,600
"""


def test_station_metadata_is_parsed_and_bad_coords_dropped():
    trips, _ = _rows(CSV_META)
    first, second, _ = trips
    assert first.origin.name == "002 - Retiro I"
    assert first.origin.lat == -34.592 and first.origin.lon == -58.3747
    assert first.dest.name == "014 - Pacifico"
    # Coordenadas en 0: se descartan, el nombre se conserva.
    assert second.origin.lat is None and second.origin.name == "002 - Retiro I"


def test_aggregate_hourly_counts_departures_and_arrivals_in_utc():
    from datetime import UTC

    from ecobici.ingest.trips import aggregate_hourly

    trips, _ = _rows(CSV_META)
    agg = aggregate_hourly(trips)
    h21 = datetime(2024, 1, 15, 21, tzinfo=UTC)  # 18 h en Buenos Aires
    h22 = datetime(2024, 1, 15, 22, tzinfo=UTC)
    assert agg.counts[("2", h21)] == [2, 1]  # 2 salidas, 1 llegada (18:30)
    assert agg.counts[("14", h21)] == [1, 1]  # 1 salida (18:20), 1 llegada (18:55)
    assert agg.counts[("14", h22)] == [0, 1]  # llegada 19:10
    assert sum(d for d, _ in agg.counts.values()) == 3
    assert sum(a for _, a in agg.counts.values()) == 3
    assert agg.stations["2"].lat == -34.592  # se queda con la metadata completa
    assert agg.stations["14"].name == "014 - Pacifico"


def test_default_url_has_year():
    from ecobici.ingest.trips import default_trips_url

    url = default_trips_url(2025)
    assert url.startswith("https://") and url.endswith("recorridos-realizados-2025.zip")
