select
    ts as hour_start,
    temperature_c,
    apparent_temp_c,
    coalesce(precipitation_mm, 0) as precipitation_mm,
    relative_humidity,
    wind_speed_kmh,
    weather_code,
    is_forecast
from {{ source('raw', 'weather_hourly') }}
