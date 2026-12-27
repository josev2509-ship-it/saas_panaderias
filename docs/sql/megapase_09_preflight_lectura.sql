-- SASTRE · inventario previo/posterior. No se ejecuta desde la aplicación.
-- psql -X -v ON_ERROR_STOP=1 -f ... con perfil de diagnóstico sólo lectura
-- y destino previamente identificado. No imprime documentos ni personas.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT current_setting('server_version') AS version_servidor,
       current_setting('transaction_read_only') AS solo_lectura,
       pg_is_in_recovery() AS en_recuperacion;

-- Si falta django_migrations, detener aquí. No simular nodos.
SELECT app, name FROM django_migrations
ORDER BY app, name;

-- Una tabla ausente exige contrastar el plan del grafo, no fabricarla.
WITH esperadas(nombre) AS (
    VALUES ('comercial_cuentaporcobrar'), ('comercial_cesionfactoring'),
           ('comercial_entidadfactoring'), ('comercial_cierrefactoring'),
           ('comercial_confirmacionliquidacionfactoring'), ('contabilidad_aplicacionumpi'),
           ('comercial_notacreditoventa'), ('comercial_notadebitoventa'),
           ('nomina_recibonomina'), ('documentos_documento')
)
SELECT nombre, to_regclass('public.' || nombre) IS NOT NULL AS presente
FROM esperadas ORDER BY nombre;

-- Conserva el predicado del índice parcial; no confundirlo con una UNIQUE sin condición.
SELECT t.relname AS tabla, i.relname AS indice, x.indisvalid, x.indisready,
       pg_get_expr(x.indpred, x.indrelid) AS predicado
FROM pg_index x
JOIN pg_class t ON t.oid=x.indrelid
JOIN pg_class i ON i.oid=x.indexrelid
JOIN pg_namespace s ON s.oid=t.relnamespace
WHERE s.nspname='public' AND x.indisunique
  AND t.relname ~ '^(comercial|compras|contabilidad|tesoreria|nomina)_'
ORDER BY 1,2;
SELECT count(*) FILTER (WHERE NOT c.convalidated) AS no_validadas
FROM pg_constraint c JOIN pg_namespace s ON s.oid=c.connamespace
WHERE s.nspname='public' AND c.contype IN ('p','u','f','c');

-- Sólo para relaciones presentes; identificar orígenes incompletos por separado.
-- Los catálogos y aliases históricos NO se correlacionan por PK.
SELECT table_name, column_name FROM information_schema.columns
WHERE table_schema='public' AND table_name IN (
    'comercial_cuentaporcobrar','comercial_cesionfactoring','comercial_entidadfactoring',
    'comercial_notacreditoventa','comercial_notadebitoventa','nomina_recibonomina')
AND (column_name IN ('factura_historica_id','factura_id','entidad_factor_id','empresa_id',
    'pdf_original','pdf_hash','pdf_generado_en','pdf_plantilla_version','contenido_hash'))
ORDER BY 1,2;

-- Controles agregados sólo sobre la versión instalada que tiene los campos.
-- Conservar la identificación del esquema y su ACL fuera de este resultado.
ROLLBACK;
