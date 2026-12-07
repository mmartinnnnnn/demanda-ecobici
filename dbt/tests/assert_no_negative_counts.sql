select * from {{ ref('int_station_hours') }} where departures < 0 or arrivals < 0
