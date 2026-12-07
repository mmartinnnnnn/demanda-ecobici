-- Atributos de calendario en hora local de Buenos Aires para cada hora de la grilla.
with hours as (
    select distinct hour_start from {{ ref('int_station_hours') }}
),

local as (
    select hour_start, hour_start at time zone 'America/Argentina/Buenos_Aires' as local_ts
    from hours
)

select
    l.hour_start,
    extract(hour from l.local_ts)::int as hour_of_day,
    extract(isodow from l.local_ts)::int as day_of_week,
    extract(month from l.local_ts)::int as month,
    (extract(isodow from l.local_ts) >= 6) as is_weekend,
    (f.fecha is not null) as is_holiday
from local l
left join {{ ref('stg_feriados') }} f on f.fecha = l.local_ts::date
