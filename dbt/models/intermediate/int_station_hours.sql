-- Grilla completa estación × hora: las horas sin recorridos valen 0 (no faltan).
-- Cada estación cubre desde su primera hasta su última hora con actividad, así una
-- estación que abrió o cerró a mitad de período no suma ceros falsos.
with bounds as (
{%- if target.type == 'duckdb' %}
    -- En DuckDB los recorridos pueden venir filtrados por fecha (API): los límites de cada
    -- estación salen de toda la historia, recortados a ese rango (ver sources.yml).
    select station_id, first_hour, last_hour
    from {{ source('raw', 'station_activity') }}
{%- else %}
    select station_id, min(hour_start) as first_hour, max(hour_start) as last_hour
    from {{ ref('stg_trips_hourly') }}
    group by station_id
{%- endif %}
),

grid as (
    select b.station_id, gs.hour_start
    from bounds b
    cross join lateral generate_series(b.first_hour, b.last_hour, interval '1 hour') as gs(hour_start)
)

select
    g.station_id,
    g.hour_start,
    coalesce(t.departures, 0) as departures,
    coalesce(t.arrivals, 0) as arrivals
from grid g
left join {{ ref('stg_trips_hourly') }} t
    on t.station_id = g.station_id and t.hour_start = g.hour_start
