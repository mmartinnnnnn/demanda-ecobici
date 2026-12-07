-- La grilla no inventa ni pierde recorridos: los totales coinciden con la carga cruda.
with raw_totals as (
    select sum(departures) as dep, sum(arrivals) as arr from {{ source('raw', 'trips_hourly') }}
),
grid_totals as (
    select sum(departures) as dep, sum(arrivals) as arr from {{ ref('int_station_hours') }}
)
select *
from raw_totals r, grid_totals g
where r.dep is distinct from g.dep or r.arr is distinct from g.arr
