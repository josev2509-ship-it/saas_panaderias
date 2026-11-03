-- SASTRE ERP: diagnóstico PRE-DEPLOY. Exclusivamente SELECT.

-- Duplicados de numeración interna.
SELECT empresa_id, numero, COUNT(*) AS cantidad, ARRAY_AGG(id ORDER BY id) AS ids
FROM comercial_notacreditoventa GROUP BY empresa_id, numero HAVING COUNT(*) > 1 ORDER BY empresa_id, numero;
SELECT empresa_id, numero, COUNT(*) AS cantidad, ARRAY_AGG(id ORDER BY id) AS ids
FROM comercial_notadebitoventa GROUP BY empresa_id, numero HAVING COUNT(*) > 1 ORDER BY empresa_id, numero;

-- Duplicados de NCF no vacío.
SELECT empresa_id, ncf, COUNT(*) AS cantidad, ARRAY_AGG(id ORDER BY id) AS ids
FROM comercial_notacreditoventa WHERE ncf <> '' GROUP BY empresa_id, ncf HAVING COUNT(*) > 1 ORDER BY empresa_id, ncf;
SELECT empresa_id, ncf, COUNT(*) AS cantidad, ARRAY_AGG(id ORDER BY id) AS ids
FROM comercial_notadebitoventa WHERE ncf <> '' GROUP BY empresa_id, ncf HAVING COUNT(*) > 1 ORDER BY empresa_id, ncf;

-- Duplicados de idempotencia no vacía.
SELECT empresa_id, clave_idempotencia, COUNT(*) AS cantidad, ARRAY_AGG(id ORDER BY id) AS ids
FROM comercial_notacreditoventa WHERE clave_idempotencia <> '' GROUP BY empresa_id, clave_idempotencia HAVING COUNT(*) > 1 ORDER BY empresa_id, clave_idempotencia;
SELECT empresa_id, clave_idempotencia, COUNT(*) AS cantidad, ARRAY_AGG(id ORDER BY id) AS ids
FROM comercial_notadebitoventa WHERE clave_idempotencia <> '' GROUP BY empresa_id, clave_idempotencia HAVING COUNT(*) > 1 ORDER BY empresa_id, clave_idempotencia;

-- Inventario fiscal disponible/vencido por empresa y tipo.
SELECT empresa_id, tipo,
       COUNT(*) FILTER (WHERE usado = FALSE AND fecha_validez >= CURRENT_DATE) AS disponibles_vigentes,
       COUNT(*) FILTER (WHERE usado = FALSE AND fecha_validez < CURRENT_DATE) AS disponibles_vencidos,
       MIN(fecha_validez) FILTER (WHERE usado = FALSE AND fecha_validez >= CURRENT_DATE) AS primera_vigencia,
       MAX(fecha_validez) FILTER (WHERE usado = FALSE AND fecha_validez >= CURRENT_DATE) AS ultima_vigencia
FROM conduces_comprobantefiscal
WHERE tipo IN ('B03','B04','E33','E34')
GROUP BY empresa_id, tipo ORDER BY empresa_id, tipo;

-- Empresas operativas sin disponibilidad para uno o más tipos fiscales.
SELECT e.id AS empresa_id, e.nombre, t.tipo
FROM conduces_empresa e
CROSS JOIN (VALUES ('B03'),('B04'),('E33'),('E34')) AS t(tipo)
WHERE NOT EXISTS (
    SELECT 1 FROM conduces_comprobantefiscal c
    WHERE c.empresa_id = e.id AND c.tipo = t.tipo AND c.usado = FALSE AND c.fecha_validez >= CURRENT_DATE
)
ORDER BY e.id, t.tipo;

-- Confirmar migraciones relacionadas antes de aplicar cualquier cambio.
SELECT app, name, applied FROM django_migrations
WHERE (app = 'conduces' AND name = '0048_alter_comprobantefiscal_tipo')
   OR (app = 'comercial' AND name IN ('0013_detallenotacreditoventa_detalle_factura_and_more','0014_notacreditoventa_clave_idempotencia_and_more','0015_solicitudanulacionnotaventa'))
ORDER BY applied NULLS FIRST, app, name;
