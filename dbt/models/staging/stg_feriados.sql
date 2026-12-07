select fecha, nombre from {{ ref('feriados_ar') }}
