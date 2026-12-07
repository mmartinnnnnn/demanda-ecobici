-- Una fila por estación y "hora de origen" t: todo lo que se sabe al terminar la hora t,
-- y como targets las salidas y llegadas de t+1, t+2 y t+3.
--
-- Regla anti-leakage: toda feature usa solo horas <= t, salvo el clima de las horas
-- objetivo. Ese clima es el observado, que hace de "pronóstico perfecto": en producción
-- se reemplaza por el pronóstico de Open-Meteo (y la evaluación lo aclara).
with base as (
    select
        h.station_id,
        h.hour_start,
        h.departures,
        h.arrivals
    from {{ ref('int_station_hours') }} h
),

windowed as (
    select
        station_id,
        hour_start,
        departures,
        arrivals,

        -- Lags recientes
        lag(departures, 1) over w as dep_lag1,
        lag(departures, 2) over w as dep_lag2,
        lag(arrivals, 1) over w as arr_lag1,
        lag(arrivals, 2) over w as arr_lag2,

        -- Promedios móviles que terminan en t
        avg(departures) over (w rows between 2 preceding and current row) as dep_roll3,
        avg(departures) over (w rows between 23 preceding and current row) as dep_roll24,
        avg(arrivals) over (w rows between 2 preceding and current row) as arr_roll3,
        avg(arrivals) over (w rows between 23 preceding and current row) as arr_roll24,
        avg(departures) over (w rows between 167 preceding and current row) as dep_roll168,
        avg(arrivals) over (w rows between 167 preceding and current row) as arr_roll168,

        -- Misma hora que el objetivo, ayer y la semana pasada (t + h - 24 y t + h - 168)
        lag(departures, 23) over w as dep_1d_h1,
        lag(departures, 22) over w as dep_1d_h2,
        lag(departures, 21) over w as dep_1d_h3,
        lag(arrivals, 23) over w as arr_1d_h1,
        lag(arrivals, 22) over w as arr_1d_h2,
        lag(arrivals, 21) over w as arr_1d_h3,
        lag(departures, 167) over w as dep_1w_h1,
        lag(departures, 166) over w as dep_1w_h2,
        lag(departures, 165) over w as dep_1w_h3,
        lag(arrivals, 167) over w as arr_1w_h1,
        lag(arrivals, 166) over w as arr_1w_h2,
        lag(arrivals, 165) over w as arr_1w_h3,

        -- Targets
        lead(departures, 1) over w as target_dep_h1,
        lead(departures, 2) over w as target_dep_h2,
        lead(departures, 3) over w as target_dep_h3,
        lead(arrivals, 1) over w as target_arr_h1,
        lead(arrivals, 2) over w as target_arr_h2,
        lead(arrivals, 3) over w as target_arr_h3,

        row_number() over w as hours_since_first
    from base
    window w as (partition by station_id order by hour_start)
)

select
    x.station_id,
    x.hour_start as origin_hour,
    s.lat,
    s.lon,

    c.hour_of_day,
    c.day_of_week,
    c.month,
    c.is_weekend,
    c.is_holiday,

    x.departures as dep_lag0,
    x.dep_lag1,
    x.dep_lag2,
    x.arrivals as arr_lag0,
    x.arr_lag1,
    x.arr_lag2,
    x.dep_roll3,
    x.dep_roll24,
    x.dep_roll168,
    x.arr_roll3,
    x.arr_roll24,
    x.arr_roll168,
    x.dep_1d_h1,
    x.dep_1d_h2,
    x.dep_1d_h3,
    x.arr_1d_h1,
    x.arr_1d_h2,
    x.arr_1d_h3,
    x.dep_1w_h1,
    x.dep_1w_h2,
    x.dep_1w_h3,
    x.arr_1w_h1,
    x.arr_1w_h2,
    x.arr_1w_h3,

    w0.temperature_c as temp_c_lag0,
    w0.precipitation_mm as precip_mm_lag0,
    w1.temperature_c as temp_c_h1,
    w1.precipitation_mm as precip_mm_h1,
    w2.precipitation_mm as precip_mm_h2,
    w3.precipitation_mm as precip_mm_h3,
    w1.wind_speed_kmh as wind_kmh_h1,

    x.target_dep_h1,
    x.target_dep_h2,
    x.target_dep_h3,
    x.target_arr_h1,
    x.target_arr_h2,
    x.target_arr_h3,

    -- Una semana de historia completa: todas las features de lag están definidas.
    (x.hours_since_first > 168) as has_full_history
from windowed x
join {{ ref('int_calendar') }} c on c.hour_start = x.hour_start
left join {{ ref('stg_stations') }} s on s.station_id = x.station_id
left join {{ ref('stg_weather') }} w0 on w0.hour_start = x.hour_start
left join {{ ref('stg_weather') }} w1 on w1.hour_start = x.hour_start + interval '1 hour'
left join {{ ref('stg_weather') }} w2 on w2.hour_start = x.hour_start + interval '2 hours'
left join {{ ref('stg_weather') }} w3 on w3.hour_start = x.hour_start + interval '3 hours'
