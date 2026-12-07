-- Aviso si más del 1 % de las filas con historia completa no tienen clima en t+1.
{{ config(severity='warn') }}
select missing, total
from (
    select count(*) filter (where temp_c_h1 is null) as missing, count(*) as total
    from {{ ref('fct_demand_features') }}
    where has_full_history and target_dep_h1 is not null
) s
where total > 0 and missing::float / total > 0.01
