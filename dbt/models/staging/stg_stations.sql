select
    station_id,
    name as station_name,
    lat,
    lon,
    address
from {{ source('raw', 'station_information') }}
