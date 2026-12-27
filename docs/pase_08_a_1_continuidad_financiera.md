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
