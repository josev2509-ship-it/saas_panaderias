# PASE 08-A.1 · Continuidad de cartera y cierre de factoring

## Inventario antes de editar

Verificados por objeto, contenido, árbol y filiación local (no por el rótulo de las ramas).
Base a5d1f85b2482cb76c34e5c69fa5750e8b3242978, sobre d06aac63040b093ae7253c03ad880377f9ebe374; rama exclusiva codex/continuidad-umpi-factoring.
Referencias 06-B 9dde3a8207a18f71923b4f915e4856e7c5a00999 (funcional cda123a4f68fd30ec479b25f87774c5907de94d9) y 06-C 918d3c0f1df89f325e7f2a958f02666f5c0014f5 (funcional be86734f47d238ef7a8eec2e036e88038c23bede).
Inicio sin modificaciones rastreadas, 17 entradas sin rastrear no vacías, diez commits del PASE 08-A. Ninguna selección global del índice.

El ancestro común acreditado por git merge-base es ba63577. La línea de los cierres sí contiene
0049, las dos identidades documentales, la ficha financiera y ambos motores. 918d3c0 también
es antecesor de codex/nomina-pagos-contabilidad, pero no de la continuidad manual
codex/revision-nomina-07c. Esta última arranca desde la línea anterior mediante los cambios de
nómina, no mediante la cadena completa de Finanzas. Comparar las rutas concretas y sus símbolos
descarta equivalencia por parche para los dos motores. Las ausencias ya se observan antes de
los diez cambios de 08-A. No se demuestra que un commit eliminara las fuentes ni el motivo de
la selección manual.

| Componente | Procedencia | d06aac6 | a5d1f85 | Adaptación y evidencia a verificar |
|---|---|---|---|---|
| Roles de empresa (dependencia de esquema) | 723ad41, conduces.0049_roles_empresariales | ausente | ausente | Modelo y restricción de asignación; no importar sistema de roles ni asignar personas. |
| CxP, movimientos, compensaciones | contabilidad.enterprise_models, compras/application/settlements | presente equivalente en lo básico | presente adaptado | Conservar bloqueos, notas, retención y exclusión por cesión; distinguir movimiento de referencia. |
| Solicitud, pago e idempotencia | 364671e, d2fcff5 y d5740cc | parcial | presente adaptado | No recortar estado. compras.test_cartera_postgresql y test_cartera_08a. |
| Resguardos | f1d0051 y 456cfe8 | parcial | presente adaptado | documentos.views y prueba de descarga privada de cartera; no reponer descarga directa antigua. |
| Reversión de notas y aplicación de retención | 06408d5 y 25fcfef | parcial | presente adaptado | compras/application/financial y settlements. Matriz de notas y anticipos y P2P transaccional de tres asistentes. |
| NC/ND ventas | comercial.0013–0016 y 0020, 4fc6f07 y 9159fe7 | parcial hasta 0015 | parcial hasta 0015 | Solo estado de modelos y contratos requeridos por la ficha, conservar control de originales. |
| CxC por dos orígenes + anticipo | 92e3440, 22002b2, e2ba57a, 5f38dad | parcial, solo O2C | parcial, solo O2C | 0017–0019, legacy_cxc, o2c_full, invoice_finance, bloqueo de cuenta y ficha. test_historical_cxc_integration y test_financial_sheet_advance. |
| AplicacionUMPI y LineaAplicacionUMPI | cda123a, contabilidad.0018_aplicacionumpi_lineaaplicacionumpi_and_more | ausente | ausente | Registro en enterprise_models, claves protegidas y cuatro restricciones. |
| Propuesta, aplicación, huella, auditoría, reversión y anulación | compras/application/umpi.py | ausente | ausente | Recuperar servicio, prohibir aplicación con tercero, comprobar permisos en servidor y vía directa. |
| Historial, formulario, enlaces y detalle UMPI | umpi_views, urls y plantillas de 06-B | ausente | parcial, lector condicional | Sustituir detección opcional por lectura real, mantener proveedor, factura y CxP de 08-A. |
| Pruebas UMPI | 9dde3a8 | ausente | ausente | compras.test_umpi_applications, compras.tests_umpi_postgresql. |
| ConfirmacionLiquidacionFactoring, CierreFactoring, movimiento/reverso y permisos | be86734, comercial.0021 | ausente (cesión básica parcial) | igual | Mantener cierres vigentes, confirmaciones, versión, referencias, restricciones y reglas. |
| Liquidación y acceso desde ambos documentos | factoring_settlement, financial_forms, o2c_full_views y parciales de 06-C | parcial, factoring sin cierre duradero | igual | Cerrar/reabrir/revertir por servicios; separar CxC, depósito y anticipo. |
| Pruebas factoring | 918d3c0 | ausente | ausente | comercial.test_factoring_settlement y tests_factoring_settlement_postgresql. |
| Nómina 07-C | 30949bb + parches preservados | presente adaptado | presente equivalente | No importar contabilidad/api.py anterior ni cambiar nomina.0006, 0007 y 0010 contra conduces.0048. |

Los reportes y las capturas de 08-A no demuestran alta, aplicación ni cierre UMPI. Los nombres originales de 06-B y el 06-C se mantienen como origen de los casos; la evidencia de carga, tablas y ejecución se separa del inventario.

## Resultado local y procedencia de la integración

Código funcional verificado: `bad32d8b88a495fdb89c8d92013491507899597b`. El commit de cierre que contiene este informe es solo
documental. Referencia conservada de 08-A: `a5d1f85b2482cb76c34e5c69fa5750e8b3242978`; sus diez commits siguen debajo del pase.

| Commit | Delimitación |
|---|---|
| d60826c | Diagnóstico, inventario anterior a la edición y diferencia de árboles. |
| ed546e5 | Dependencias de esquema, 0018 de UMPI y 0021 originales, modelos y nueva convergencia. |
| f84be7b | Cuenta con dos orígenes, ficha de factura/CxC, motor y pantallas de 06-C. Se conservaron los enlaces fiscales de la base y las rutas de notas. |
| dcf43d1 | Servicio y vistas de 06-B, compensación y reversión por línea, historial integrado en proveedor y CxP de 08-A. |
| bad32d8 | Ocho pruebas de integración cruzada, con caso de asientos reales sin sustituir la contabilización. |

### Grafo de migración probado

Los archivos históricos recuperados son iguales a los de 06-C (comparación Git de las rutas de
migraciones). No se reordenaron padres antiguos, ni se ejecutaron marcas de aplicación artificiales.
Antes de la convergencia se comprobaron el conflicto de hojas y el SQL contra PostgreSQL:
el prefijo 0018 por sí solo no había demostrado una incompatibilidad de operaciones.

- `contabilidad.0018_solicitudpago_longitud_estado` solo amplía SolicitudPago.estado
  a varchar(24); puede requerir bloqueo DDL de la tabla.
- `contabilidad.0018_aplicacionumpi_lineaaplicacionumpi_and_more` crea las dos tablas y cuatro restricciones de
  importe/unicidad. No toca SolicitudPago. Comparte padre 0017; requiere también catalogos.0002,
  comercial.0020, compras.0007, conduces.0049 y el modelo de usuario.
- `contabilidad.0019_convergencia_solicitudpago_umpi` depende de **ambas** hojas; no necesita operaciones
  de datos, porque son objetos independientes. En cada actualización se ejecutó la hoja que faltaba.
- Comercial después de 0015: PDF original de notas → base de anticipo → origen documental
  exclusivo de CxC → vencimiento histórico opcional → esquema fiscal → confirmación y cierre
  versionado. 0021 exige 0020, compras.0007, catalogos.0002 y usuario intercambiable.
- Conduces 0049 es necesaria por la dependencia de 0020. Se añade el modelo y unicidad por
  empresa, perfil y código, sin habilitar un motor de roles nuevo ni asignar personas. No se
  alteraron los tres padres directos hacia 0048 de Nómina (0006, 0007 y 0010). No se tocó
  documentos, nómina ni el servicio de pago de proveedor de 08-A.

Nodos seleccionados (inventario, no orden de ejecución):

```text
catalogos.0002_tasacambio
comercial.0016_notacreditoventa_pdf_generado_en_and_more
comercial.0017_cesionfactoring_base_anticipo_and_more
comercial.0018_cuentaporcobrar_cliente_nombre_and_more
comercial.0019_alter_cuentaporcobrar_fecha_vencimiento
comercial.0020_gestion_fiscal_notas
comercial.0021_cierrefactoring_confirmacionliquidacionfactoring_and_more
compras.0007_inabie_order_draft
conduces.0048_alter_comprobantefiscal_tipo
conduces.0049_roles_empresariales
contabilidad.0017_solicitudpago_programacion
contabilidad.0018_aplicacionumpi_lineaaplicacionumpi_and_more
contabilidad.0018_solicitudpago_longitud_estado
contabilidad.0019_convergencia_solicitudpago_umpi
nomina.0006_incidenciacalculonomina_referenciasalariociclo_and_more
nomina.0007_acumuladoinicialregalia_aplicacionobligacionnomina_and_more
nomina.0010_recibonomina_contenido_hash_and_more
```

### Tres bases independientes · PostgreSQL 17.12

Servidor local 127.0.0.1 y datos sintéticos. Se creó cada esquema por migrate real desde el
árbol correspondiente; sin descensos, importaciones, reparaciones, tablas manuales ni migraciones
simuladas. Historial consistente, sin plan pendiente. Comparación por huella SHA-256 del conjunto
ordenado de las columnas anteriores no vacías protegidas en las aplicaciones financieras, compras,
empresa, documentos y auditoría; se contrastó además el historial previo y los efectos de negocio.

| Partida y recorrido | Resultado | Evidencia |
|---|---|---|
| Vacía | 169/169, 410 tablas por introspección | Cuatro tablas principales recuperadas, cuatro restricciones financieras UMPI y dos índices únicos condicionales de vigencia. |
| 08-A · a5d1f85 | 160 conservadas + 9 | 29 tablas / 70 filas de control. Factura 10 000, pago 4 000, saldo 6 000, una orden, solicitud PENDIENTE_APROBACION, documento confidencial con el mismo vínculo y digest. |
| 06-C · 918d3c0 | 162 conservadas + 7 | 26 tablas / 73 filas. Lote 12 000, dos líneas y dos compensaciones aplicadas, CxP 3 000 y 3 000, CxC 88 000 y un cierre vigente. SolicitudPago.estado 15 → 24. |

En los tres destinos: CierreFactoring y ConfirmacionLiquidacionFactoring de comercial,
AplicacionUMPI y LineaAplicacionUMPI de contabilidad, ninguna restricción sin validar, ningún
índice no válido o no preparado en el esquema público, hojas sin plan restante.
El historial antiguo se ensayó delimitando **solo en la copia temporal del servicio para la
siembra** el bloqueo de la cesión al registro propio por su relación opcional PostgreSQL.
No se cambiaron las migraciones del origen. El fixture anterior de UMPI usa los dobles
contables originales. No se deduce de él la contabilización real: esta se ensayó por separado
en el sistema integrado. No se afirma que cualquier otro historial sea compatible.

### Recorrido operativo y límites

| Entrada | Autorización y motor | Comprobación |
|---|---|---|
| compras:umpi_lista y umpi_detalle | Compras activa y contabilidad.view_compensacionp2p | Empresa efectiva, cabecera, origen y líneas consistentes. Enlaces condicionados a cada permiso. |
| compras:umpi_crear, umpi_aplicar y umpi_anular | contabilidad.aplicar_compensacion_p2p | Propuesta agrupada sin descuento. CxC antes que CxP por PK estable; cuota, referencia, empresa y moneda. POST para mutaciones. |
| compras:umpi_linea_revertir | contabilidad.revertir_compensacion_p2p | Movimiento compensatorio con motivo y auditoría; el reverso genérico no salta la línea. |
| Proveedor, factura recibida y cartera CxP | Permisos independientes de consulta y módulo de compras | El grupo explica las compensaciones; nunca se suma como segundo pago. Se conserva el auxiliar y el acceso protegido a soportes. |
| comercial:cxc_lista, cxc_detalle y factura_financiera | view_cuentaporcobrar o view_facturaventa según el documento | Origen histórico u O2C expreso, aunque coincida la PK; consulta sin importación automática. |
| Movimiento y factoring_confirmar_liquidacion | gestionar_factoring_o2c y, para pago estatal, registrar_cobro | Cuadre, confirmación y referencia. Depósito del factor no se aplica como pago del cliente. |
| factoring_cerrar, factoring_reabrir y factoring_revertir_movimiento | cerrar_factoring_o2c, reabrir_factoring_o2c, revertir_movimiento_factoring | POST y controles de empresa, operación, versión y cierre. La transición simple no liquida. |

Los permisos anteriores son los comprobados por los endpoints y motores, no una concesión de
acceso por el nombre del menú. No se alteraron permisos productivos. Las referencias del soporte
no son enlaces públicos de almacenamiento. Se mantiene el bloqueo de UMPI sobre factoring
activo en aplicación y reverso. No se implementó distribución de deducciones con un tercero.

### Resultados financieros y concurrencia

- Propuesta sin movimientos. Tras 7 000 + 5 000, CxP 10 000/8 000 y CxC 100 000 quedan
  en 3 000/3 000/88 000. Reenvío sin duplicación. Cobro posterior de 10 000 → 78 000;
  reversión solo de B por 5 000 → 3 000/8 000/83 000, incluso al repetir el reverso.
  Verificados vínculos de asiento, estados, comprobaciones del historial y consultas sin efectos.
- Los tres casos PG UMPI cubren lotes distintos sobre la misma CxP, reenvío simultáneo del
  mismo lote y rollback del grupo. Los dos casos PG de cartera cubren reenvío y dos egresos
  sobre el mismo saldo. También sigue el recorrido de pago 4 000 + 6 000 y el test de URL privada.
- Siete casos PG de factoring: dos cierres, repetición del depósito, misma clave con contenido
  distinto, cierre frente al último depósito, cierre frente a reverso, error intermedio de cierre y
  reenvío de reapertura antigua. Se mantuvieron barreras, aserciones y liberación de conexiones.
  Se eliminó el bloqueo del lado opcional del JOIN en el ORM sin quitar el bloqueo de cuenta,
  línea ni cesión. Los reintentos de un depósito automático usan el reparto original y validan
  la huella, en vez de recalcular el anticipo contra el neto ya modificado.
- El actor sintético concurrente de UMPI recibe el permiso contable de aplicación dentro de la
  prueba. Se acortaron números de fixture para respetar varchar de PostgreSQL, sin eliminar casos.
  Se probó separación de facultades, empresa forzada, sustitución de factura e inconsistencia
  de cliente, idempotencia, anulación, fallo atómico y cesión sobrevenida.
- En la muestra separada de factoring: cedido 88 000, comisión 2 640, neto y depósitos
  85 360, reserva retenida, liberada y recibida 10 000. Diferencia cero antes de confirmar.
  La consulta no cierra el expediente. Se verifican también faltante, exceso, moneda, reverso,
  reapertura y prohibición de revertir aisladamente un desembolso integrado.

### Regresión final en PostgreSQL (sin sumar repeticiones)

| Aplicación | Casos | Aprobadas | Fallidas | Errores | Omitidas |
|---|---:|---:|---:|---:|---:|
| Compras | 309 | 309 | 0 | 0 | 0 |
| Comercial completo | 253 | 252 | 1 | 0 | 0 |
| Contabilidad | 61 | 61 | 0 | 0 | 0 |
| Tesorería | 21 | 21 | 0 | 0 | 0 |
| Documentos | 16 | 16 | 0 | 0 | 0 |
| Core empresarial | 4 | 4 | 0 | 0 | 0 |
| Nómina · pagos, contabilidad y concurrencia | 33 | 33 | 0 | 0 | 0 |
| **Total único** | **697** | **696** | **1** | **0** | **0** |

Dentro de Compras: 282 anteriores + 16 funcionales UMPI + 3 de concurrencia UMPI y
8 cruces de continuidad. El conjunto de 384 de 08-A queda cubierto. En Comercial se
repitió la selección sin el módulo de CRM: 234/234 (21 de liquidación y siete PostgreSQL,
además de CxC, O2C, notas, origen histórico, permisos y pruebas de cobro concurrente).
El resultado pertinente de continuidad es **678/678** (444 + 234), no 678 casos adicionales.
Se ejecutaron también las 19 de CRM dentro de Comercial: 18 OK y un fallo.
Nómina incluye 27 de pagos/contabilidad y seis PostgreSQL para proteger los efectos de 07-C,
no es la totalidad de Nómina. La corrida intermedia de 694 se sustituyó por estas dos suites
sobre el árbol funcional terminado. No se suman reruns ni se cuentan fixtures como tests.

**Desviación anterior al pase:** `comercial.tests_crm.CRMEnterpriseTest.test_dashboard_query_budget`
registra 21 consultas con un máximo de 20. Se reprodujo de forma independiente en la copia
inicial de a5d1f85 con PostgreSQL. No se alteraron CRM, el límite ni la prueba.
Es una incidencia de rendimiento reproducible, no una excepción contable ni una suite
comercial íntegramente verde. Hace falta corregirla de forma separada antes de declarar
la regresión general satisfactoria.

### Reproducción acotada

Solo con settings aislados verificados y PostgreSQL desechable. Tras cada recorrido se
comprobó el grafo sin pendientes. Se verificaron check, migrate --check, el plan SQL,
makemigrations --check --dry-run y git diff --check. Los identificadores de prueba se
obtienen de los logs locales p8final, o2cfinal y rama81, no del número de archivos.

```text
python manage.py migrate --plan
python manage.py migrate --noinput
python manage.py migrate --check
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test compras contabilidad tesoreria documentos core.tests.test_enterprise_reorganization nomina.test_payments_postgresql nomina.test_payments_accounting --keepdb --noinput -v 2
python manage.py test comercial --keepdb --noinput -v 2
python manage.py test comercial.test_factoring_settlement comercial.test_financial_sheet_advance comercial.test_historical_cxc_integration comercial.test_invoice_financial_management comercial.tests comercial.tests_configuracion comercial.tests_o2c comercial.tests_o2c_financial_hardening comercial.tests_o2c_full comercial.tests_o2c_http_security comercial.tests_o2c_multicurrency_flows comercial.tests_o2c_query_budgets comercial.tests_o2c_security_hardening comercial.tests_o2c_semantic_e2e comercial.tests_pedidos comercial.tests_sales_notes comercial.tests_factoring_settlement_postgresql comercial.tests_financial_postgresql comercial.tests_notes_postgresql --keepdb --noinput -v 2
git diff --check a5d1f85..HEAD
```

### Evidencia y decisión

Escritorio y móvil: 13 pares, 26 capturas en Chrome de las respuestas reales a un cliente Django
autenticado. Los HTML locales conservan los estilos y se revisaron sin sesión reutilizable, formularios
conectados ni scripts externos. No se inyectaron importes. No constituye prueba con teléfono físico
o recorrido automatizado de JavaScript. Se corrigió el ancho del formulario y el listado en 390 px,
la identificación documental del selector y el contexto de las páginas. Las últimas columnas del
detalle se alcanzan desplazando la tabla; se verificó con la acción de reverso.

Paquete local `.codex_tmp/pase08a1_local/evidencia-08a1.zip` · índice `evidencia/indice.html` · SHA-256
`198D0650A30D208CC243FF8590D130DD5EC62D05E9D8234177FD0C5E8349F197`. Sin credenciales, trazas de sesión ni datos reales en el paquete.
La serie visual ilustra la reversión sin cobro intermedio: 93 000. La prueba con el cobro real
del escenario sintético termina en 83 000; son dos situaciones distintas. El índice contiene
también CxP, proveedor, soporte, CxC, listado, propuesta, detalle, cuadre y estado liquidado.

**GO técnico financiero limitado al entorno local**. No equivale a aprobación de la regresión
general, de la configuración real de empresas ni del entorno productivo. El estado global
es NO-GO por CRM. Compatibilidad con el destino, históricos reales, cuentas y roles por empresa,
almacenamiento recuperable y reglas del tercero siguen fuera. No se inicia 08-B ni se autoriza
operar sobre datos existentes. Sin publicación, merge, configuración remota, cambios en main
o en el PR #1.

### Archivos intervenidos

El inventario del código validado contiene 56 rutas, incluido este informe:

- `comercial/api/cxc.py`
- `comercial/api/finanzas.py`
- `comercial/application/factoring_settlement.py`
- `comercial/application/financial_integration.py`
- `comercial/application/invoice_finance.py`
- `comercial/application/legacy_cxc.py`
- `comercial/application/o2c_full.py`
- `comercial/financial_forms.py`
- `comercial/management/commands/conciliar_facturas_historicas_cxc.py`
- `comercial/migrations/0016_notacreditoventa_pdf_generado_en_and_more.py`
- `comercial/migrations/0017_cesionfactoring_base_anticipo_and_more.py`
- `comercial/migrations/0018_cuentaporcobrar_cliente_nombre_and_more.py`
- `comercial/migrations/0019_alter_cuentaporcobrar_fecha_vencimiento.py`
- `comercial/migrations/0020_gestion_fiscal_notas.py`
- `comercial/migrations/0021_cierrefactoring_confirmacionliquidacionfactoring_and_more.py`
- `comercial/models_o2c4.py`
- `comercial/o2c_full_views.py`
- `comercial/templates/comercial/o2c_full/_factoring_section.html`
- `comercial/templates/comercial/o2c_full/_financial_history.html`
- `comercial/templates/comercial/o2c_full/_financial_summary.html`
- `comercial/templates/comercial/o2c_full/_umpi_section.html`
- `comercial/templates/comercial/o2c_full/cxc_detalle.html`
- `comercial/templates/comercial/o2c_full/cxc_lista.html`
- `comercial/templates/comercial/o2c_full/factura_financiera.html`
- `comercial/templates/comercial/o2c_full/lista.html`
- `comercial/test_factoring_settlement.py`
- `comercial/test_financial_sheet_advance.py`
- `comercial/test_historical_cxc_integration.py`
- `comercial/test_invoice_financial_management.py`
- `comercial/tests_factoring_settlement_postgresql.py`
- `comercial/tests_financial_postgresql.py`
- `comercial/tests_notes_postgresql.py`
- `comercial/tests_o2c_financial_hardening.py`
- `comercial/urls.py`
- `compras/application/settlements.py`
- `compras/application/umpi.py`
- `compras/cartera.py`
- `compras/consultas_08a.py`
- `compras/settlements_views.py`
- `compras/templates/compras/operacion/base.html`
- `compras/templates/compras/operacion/historia.html`
- `compras/templates/compras/umpi/detalle.html`
- `compras/templates/compras/umpi/form.html`
- `compras/templates/compras/umpi/lista.html`
- `compras/test_continuidad_08a1.py`
- `compras/test_umpi_applications.py`
- `compras/tests_umpi_postgresql.py`
- `compras/umpi_views.py`
- `compras/urls.py`
- `conduces/migrations/0049_roles_empresariales.py`
- `conduces/models.py`
- `conduces/views.py`
- `contabilidad/enterprise_models.py`
- `contabilidad/migrations/0018_aplicacionumpi_lineaaplicacionumpi_and_more.py`
- `contabilidad/migrations/0019_convergencia_solicitudpago_umpi.py`
- `docs/pase_08_a_1_continuidad_financiera.md`


#### Alcance del dictamen

Probado localmente contra el árbol funcional indicado (el informe no forma parte del ejecutable).
No se probó una vinculación fiscal, tratamiento UMPI de terceros ni carga de documentos originales
con servicios externos. Durante la simulación histórica y pruebas focales no se corrigieron
saldos por SQL. La selección ampliada de Comercial se mantuvo incluso al fallar el presupuesto
del CRM; el conjunto pertinente fuera de CRM se volvió a ejecutar por separado. PostgreSQL
temporal fue detenido con salida 0. El archivo de soporte de control es sintético, no un PDF
productivo ni evidencia de recuperación sobre almacenamiento remoto.
