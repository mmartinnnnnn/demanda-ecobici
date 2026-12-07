-- Una sola fila por estación y hora en la serie.
select station_id, hour_start, count(*)
from {{ ref('stg_trips_hourly') }}
group by 1, 2
having count(*) > 1
