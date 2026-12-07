-- Chequeo anti-leakage sobre una muestra: cada lag y cada target tiene que coincidir con
-- la hora que dice representar en la grilla.
{% set sample_filter = "extract(day from f.origin_hour) = 15 and extract(hour from f.origin_hour) = 12" %}
select f.station_id, f.origin_hour
from {{ ref('fct_demand_features') }} f
join {{ ref('int_station_hours') }} t1
    on t1.station_id = f.station_id and t1.hour_start = f.origin_hour + interval '1 hour'
left join {{ ref('int_station_hours') }} p1
    on p1.station_id = f.station_id and p1.hour_start = f.origin_hour - interval '1 hour'
left join {{ ref('int_station_hours') }} w1
    on w1.station_id = f.station_id and w1.hour_start = f.origin_hour + interval '1 hour' - interval '168 hours'
where {{ sample_filter }}
  and (
      f.target_dep_h1 is distinct from t1.departures
      or f.target_arr_h1 is distinct from t1.arrivals
      or f.dep_lag1 is distinct from p1.departures
      or (f.has_full_history and f.dep_1w_h1 is distinct from w1.departures)
  )
