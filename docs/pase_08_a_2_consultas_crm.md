# PASE 08-A.2 · Presupuesto de consultas del tablero CRM

**GO local para 08-A.2.** La petición original pasó de 21 a 15 consultas (6 menos,
28,57 %). El límite sigue siendo **como máximo 20**. El cambio no es de interfaz:
se mantienen los mismos indicadores y las mismas listas.

## Referencias

- Rama local: `codex/crm-presupuesto-consultas`, creada directamente desde `43d6546c571421c49628441f3f34b747da62b15b`
  de `codex/continuidad-umpi-factoring`. Se comprobaron los seis commits de 08-A.1 y los
  diez de 08-A, sin cambios rastreados ni de índice al inicio. Las 17 entradas
  no rastreadas anteriores se mantuvieron al margen de los commits.
- `95f0b76f8e4d495fae58c2ded6a8798c55fc92b6` · último cambio funcional, `comercial/selectors_crm.py`.
- `85545b0315dca0fc77b6e8ce4d21ab607940e7db` · última revisión de código ensayada, añade solo la prueba de regresión en
  `comercial/tests_crm.py`. Se mantuvo íntegro el caso anterior.
- HEAD de cierre: el commit inmediatamente posterior que añade solo este informe.
  Para resolver su SHA sin una referencia circular, incluso si la rama avanza:

```sh
git log --reverse --format=%H 85545b0315dca0fc77b6e8ce4d21ab607940e7db..codex/crm-presupuesto-consultas -- docs/pase_08_a_2_consultas_crm.md
```

La primera línea identifica el cierre; `git rev-parse HEAD` lo confirma al terminar el pase.
Los resultados se atribuyen al árbol de código de `85545b0`; el cierre no modifica
los archivos ejecutados. No se incluyen scripts locales, trazas ni datos de prueba en el índice.

## Contrato observado antes de editar

Caso: `comercial.tests_crm.CRMEnterpriseTest.test_dashboard_query_budget`. El test original,
ubicado ahora al final de `comercial/tests_crm.py`, no mide un servicio suelto. Con
`django.test.TestCase` prepara dos superusuarios sintéticos activos y dos empresas
(CRM A y CRM B), uno por empresa. En el caso vacío no crea prospectos,
oportunidades ni actividades. El usuario de CRM A inicia sesión con `force_login`
**antes** de la captura, sin roles adicionales y sin precargar el tablero. No hay filtros GET.

Se mide `self.client.get(reverse("comercial:crm_dashboard"))` con
`CaptureQueriesContext(connection)`, alias `default`. Se exige HTTP 200 y
`self.assertLessEqual(len(queries),20)`: no es `assertNumQueries(20)`.
El GET recorre /comercial/crm/ → comercial.urls → comercial.crm_views.dashboard
→ _empresa → resumen_crm, pipeline y las tres listas. Incluye autenticación, resolución
de la empresa efectiva, procesadores de contexto y evaluación de la plantilla
`comercial/crm/dashboard.html` porque la vista usa render síncrono. La preparación
de usuarios, escritura de sesión y conexión inicial del contador quedan fuera.
No se desconectó middleware ni se excluyó SQL de ese intervalo.

Python 3.13.3, Django 6.0.4 y PostgreSQL 17.12 real, servidor local temporal restringido
a 127.0.0.1. Dos bases sintéticas independientes, migradas desde vacío con las 169
migraciones reales en el árbol base. La medición anterior y posterior se hizo en la misma
base focal, mismo alias, configuración local aislada y cliente Django. Cada medición
independiente arrancó en un proceso distinto, con caché local al proceso y sin GET previo.
La suite completa usó la otra base. Se verificaron servidor, puerto, base, usuario de ensayo
y proveedor antes de medir. Se usó almacenamiento local y correo en memoria.

Se contrastó la semántica con la implementación instalada de
`django.test.utils.CaptureQueriesContext` de Django 6.0.4: el intervalo va de
`initial_queries` a `final_queries`. Un observador temporal en el directorio de pruebas
recogió la lista **después** de finalizar ese contexto del caso original y antes de la
aserción, sin reiniciar ni ampliar el contador. Se eliminaron literales y números de
las trazas de diagnóstico. También se ejecutó el test normal sin observador en aislamiento
y dentro de ambas suites. La medición adicional de la ficha con datos no sustituye el
escenario vacío.

## Perfil SQL y causa

| Finalidad en la misma petición | Antes | Después | Posiciones antes → después |
|---|---:|---:|---|
| Sesión y usuario | 2 | 2 | 1–2 → 1–2 |
| Perfil y empresa, primera resolución | 2 | 2 | 3–4 → 3–4 |
| Prospectos: total, nuevos, contactados, calificados y convertidos | 5 | 1 | 5–9 → 5 |
| Oportunidades: abiertas, ganadas y perdidas | 3 | 1 | 10–12 → 6 |
| Actividades pendientes y vencidas | 2 | 2 | 13–14 → 7–8 |
| Pipeline por etapa y moneda | 1 | 1 | 15 → 9 |
| Perfil, empresa, perfil en el recorrido de render | 3 | 3 | 16–18 → 10–12 |
| Listas de próximas, vencidas y estancadas | 3 | 3 | 19–21 → 13–15 |
| **Total** | **21** | **15** | **6 viajes menos, 5 de margen** |

La consulta número 21 era la lista de oportunidades estancadas. No era prescindible. La
causa evitable fue ejecutar ocho COUNT independientes en el resumen para dos conjuntos
ya filtrados por empresa. El problema se reproduce sin filas comerciales: no es evidencia
de un N+1. Las consultas de perfil/empresa se conservaron; no equivalen a permisos
prescindibles. El perfil de superusuario no muestra una consulta separada de permisos.
Con los parámetros normalizados coinciden en orden las otras trece sentencias y todas
las consultas del intervalo son SELECT. Ejemplos del SQL capturado, sin literales:

```sql
-- Antes: dos de los cinco conteos independientes de prospectos.
SELECT COUNT(*) AS "__count" FROM "comercial_prospecto" WHERE ("comercial_prospecto"."empresa_id" = ? AND "comercial_prospecto"."estado" = '?');
SELECT COUNT(*) AS "__count" FROM "comercial_prospecto" WHERE "comercial_prospecto"."empresa_id" = ?;
-- Antes: abiertas; ganadas y perdidas requerían otras dos sentencias.
SELECT COUNT(*) AS "__count" FROM "comercial_oportunidadcomercial" WHERE ("comercial_oportunidadcomercial"."empresa_id" = ? AND NOT ("comercial_oportunidadcomercial"."etapa" IN ('?', '?', '?')));

-- Después: dos filas escalares, una por modelo, sin unir sus relaciones.
SELECT COUNT("comercial_prospecto"."id") AS "prospectos", COUNT("comercial_prospecto"."id") FILTER (WHERE "comercial_prospecto"."estado" = '?') AS "nuevos", COUNT("comercial_prospecto"."id") FILTER (WHERE "comercial_prospecto"."estado" = '?') AS "contactados", COUNT("comercial_prospecto"."id") FILTER (WHERE "comercial_prospecto"."estado" = '?') AS "calificados", COUNT("comercial_prospecto"."id") FILTER (WHERE "comercial_prospecto"."estado" = '?') AS "convertidos" FROM "comercial_prospecto" WHERE "comercial_prospecto"."empresa_id" = ?;
SELECT COUNT("comercial_oportunidadcomercial"."id") FILTER (WHERE NOT ("comercial_oportunidadcomercial"."etapa" IN ('?', '?', '?'))) AS "oportunidades_abiertas", COUNT("comercial_oportunidadcomercial"."id") FILTER (WHERE "comercial_oportunidadcomercial"."etapa" = '?') AS "ganadas", COUNT("comercial_oportunidadcomercial"."id") FILTER (WHERE "comercial_oportunidadcomercial"."etapa" = '?') AS "perdidas" FROM "comercial_oportunidadcomercial" WHERE "comercial_oportunidadcomercial"."empresa_id" = ?;
```

Los interrogantes son marcadores de anonimización, no parámetros para ejecutar manualmente.
La mejora reduce las diez lecturas del resumen a cuatro; no se afirma una reducción proporcional
de milisegundos. Siguen ejecutándose las consultas independientes de actividades, que pueden
solaparse: una pendiente con fecha pasada también está vencida. No se materializan los
documentos en memoria para contarlos, no se añade caché, índices, configuración global,
joins entre familias, consultas de relleno ni cambios de acceso. Se conserva el orden de los
indicadores utilizado por resumen.items, la tasa redondeada a dos decimales con denominador
cero protegido y las terminales GANADA, PERDIDA y CANCELADA excluidas de abiertas.

Los consumidores directos son dashboard, reportes y el adaptador
`comercial.api.crm.obtener_resumen_crm`. No se cambiaron la ruta, la vista, los controles,
el selector de empresa, los formularios, el pipeline, sus monedas, los filtros de fecha ni
los tres topes de ocho filas y sus ordenaciones. No cambió el HTML, CSS o disposición;
la comprobación de contenido fue sobre las respuestas renderizadas de Django, sin requerir
otra revisión visual de las capturas financieras.

## Validación

El caso adicional `test_dashboard_resumen_con_varios_estados_y_otra_empresa` recorre la página vacía y luego la misma sesión
con dos empresas, seis prospectos propios, uno ajeno con el mismo número, cinco oportunidades
vinculadas al mismo prospecto y actividades de ambas empresas. Verifica presupuesto
con filas, orden y contenido de los once indicadores, tasa 16,67 %, conversión en vacío,
sumatoria del pipeline, actividad próxima y atrasada, exclusión ajena y API. El caso original
no fue desplazado fuera de su suite ni se modificaron sus datos o su límite. Se conservaron
los casos de reportes, acceso cruzado y métodos de acción.

| Ejecución | Aprobadas | Fallidas | Errores | Omitidas |
|---|---:|---:|---:|---:|
| Base · caso original (21 consultas, fallo esperado al reproducir) | 0 | 1 | 0 | 0 |
| Corregido · caso original aislado (15 consultas; máximo 20) | 1 | 0 | 0 | 0 |
| CRM, incluye ambos casos de tablero | 20 | 0 | 0 | 0 |
| Comercial completo, incluye los 20 de CRM | 254 | 0 | 0 | 0 |

Son **254 pruebas distintas** aprobadas en el módulo actual, no 275. Las repeticiones de
medición y las ejecuciones focales no aumentan el total. No quedaron casos sin ejecutar en
Comercial. Los comandos equivalentes bajo settings locales aislados —nunca con variables
de producción— son:

```text
python manage.py migrate --noinput
python manage.py test comercial.tests_crm.CRMEnterpriseTest.test_dashboard_query_budget --keepdb --noinput -v 2
python manage.py test comercial.tests_crm --keepdb --noinput -v 2
python manage.py test comercial --keepdb --noinput -v 2
python manage.py check
python manage.py makemigrations --check --dry-run
git diff --check 43d6546..HEAD
```

Check sin incidencias, sin migraciones nuevas. El selector compartido tiene consumidores
exclusivamente comerciales. Por ello no se repitieron las otras 444 pruebas de 08-A.1,
la suite completa de otros módulos ni los tres recorridos históricos de actualización.
Las 169 migraciones aplicadas en las bases de este pase son preparación, no una recertificación
del PASE 08-A.1. El resultado anterior, conservado en
[pase_08_a_1_continuidad_financiera.md](pase_08_a_1_continuidad_financiera.md), corresponde
al código `bad32d8b88a495fdb89c8d92013491507899597b` y al informe
`43d6546c571421c49628441f3f34b747da62b15b`: 696/697 entonces, con ese mismo fallo de CRM. Sus
pruebas de UMPI y factoring (incluidas 3 y 7 concurrentes, respectivamente) y la evidencia
de compras se conservan; sí se ejercitó de nuevo el factoring que pertenece a Comercial.
No se suman resultados de revisiones distintas. No se afirma 697/697 en la revisión nueva.

## Dictamen

GO local del PASE 08-A.2, sin migraciones. No se tocaron UMPI, bloqueo a terceros con
factoring activo, asientos, cesiones, Nómina, dependencias hacia conduces.0048, compatibilidad
contabilidad.0019, pagos, documentos privados, existencias ni saldos. PostgreSQL aislado
detenido al finalizar. No se realizó push, merge, cambio en main/PR #1, publicación,
acceso a producción, despliegue ni trabajo de 08-B. Los controles del pase 09 y la
autorización del destino siguen siendo independientes.
