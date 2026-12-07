-- Una fila por estación y hora. Suma los archivos anuales (un recorrido que cruza el
-- año nuevo aporta su llegada al archivo del año en que salió).
select
    station_id,
    hour_start,
    sum(departures)::int as departures,
    sum(arrivals)::int as arrivals
from {{ source('raw', 'trips_hourly') }}
group by station_id, hour_start
