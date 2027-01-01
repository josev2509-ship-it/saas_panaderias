# Nómina — PASE 07-B

## Alcance implementado

- Obligación mensual única por empresa, empleado, concepto y ciclo.
- Plan determinista Q1/Q2: ambas quincenas, solo Q1 o solo Q2; la segunda parte absorbe la diferencia de centavos.
- Aplicación provisional, efectiva y reversada separadas. Calcular un borrador no reduce saldos.
- AFP, SFS, ISR y aportes patronales se cuantifican una vez al mes y luego se distribuyen; los topes y la exención ISR no se duplican por quincena.
- Asignaciones particulares con método, base admitida, vigencia, distribución, fundamento, soporte, prioridad y límite.
- Catálogo 2026 versionado, idempotente y sin red durante migraciones.
- Consulta institucional iniciada por el usuario contra TSS y DGII, comparación, evidencia hash y adopción transaccional versionada.
- Préstamos con última cuota por remanente, identidad estable del período, aplicación definitiva única y reversión idempotente.
- Regalía anual persistente con fuentes nativas, acumulados iniciales documentados, proyección de diciembre identificada, aprobación separada y PDF histórico de cálculo.

## Vigencias precargadas

| Intervalo | SFS trabajador | AFP trabajador | SFS empleador | SVDS empleador | Tope SFS | Tope SVDS | Tope SRL |
|---|---:|---:|---:|---:|---:|---:|---:|
| 01/01/2026–31/01/2026 | 3.04% | 2.87% | 7.09% | 7.10% | 216,748.00 | 433,496.00 | 86,699.20 |
| 01/02/2026–31/12/2026 | 3.04% | 2.87% | 7.09% | 7.10% | 232,230.00 | 464,460.00 | 92,892.00 |

El SRL precarga solo la cuota fija de 1%. El componente variable de 0.10%–0.30% depende de la clasificación de riesgo de la empresa y no se inventa. La escala ISR 2026 conserva cuatro tramos. No se prolonga automáticamente a 2027.

## Fuentes y adaptadores

- TSS: `https://www.tss.gob.do/preguntas-frecuentes/`. Extrae la matriz completa trabajador/empleador, el rango variable SRL y los tres topes. Rechaza una tabla parcial o valores no reconocidos.
- DGII: `https://www.dgii.gov.do/cicloContribuyente/obligacionesTributarias/principalesImpuestos/Paginas/impuestoSobreRenta.aspx`. Extrae ejercicio, límites, importes fijos y tasas de la escala. Un cambio estructural queda en revisión.
- Resoluciones documentales del catálogo: Resolución TSS 01-2025 y DDG-AR1-2026-00001.

La descarga usa HTTPS, lista blanca institucional, redirecciones validadas, límite de 2 MB y tiempo máximo. No envía datos de empleados, salarios o empresas. INFOTEP, CNSS, Ministerio de Trabajo y disposiciones futuras permanecen como fuentes documentales/manuales hasta disponer de un formato público que pueda extraerse con la misma garantía.

## Reglas funcionales

- `100.01` en ambas quincenas se programa `50.01 + 50.00`.
- Un porcentaje se aplica a una base identificada; `0.05` significa 5%.
- Q2 calculada antes que Q1 conserva el mismo plan.
- Un cambio posterior a una aplicación efectiva no reescribe la aplicación. Si reduce el objetivo o cambia la distribución, requiere revisión.
- Las nóminas extraordinarias no consumen préstamos ni asignaciones mensuales ordinarias.
- Un préstamo de `100.00 / 3` aplica `33.33`, `33.33`, `33.34` y solo queda pagado con saldo cero.
- La regalía usa total ordinario elegible anual / 12. Horas extra no se incluyen. Los conceptos adicionales solo se incluyen si fueron clasificados con `acumula_regalia`.
- Un acumulado inicial que se solapa con nóminas nativas se rechaza.
- Guardar o aprobar regalía no registra un pago ni movimiento de tesorería.

## Inventario y brechas

| Área | Estado 07-B | Pendiente concreto |
|---|---|---|
| Salario, calendario y quincenas | Reutiliza `MENSUAL_QUINCENAL_V1` | Calendario real y políticas de meses parciales continúan pendientes |
| Horas extra | Integradas; gravables y excluidas de regalía | Nocturnidad/feriados requieren reglas propias verificadas |
| AFP/SFS/ISR/SRL/INFOTEP | Motor mensual versionado | Clasificar riesgo SRL de cada empresa; formatos oficiales restantes |
| Descuentos particulares | Configuración y aplicación trazable | Órdenes judiciales y supuestos especiales no usan el flujo genérico |
| Préstamos/adelantos | Cuota, remanente, identidad y reversión | Pagos externos requieren el hecho financiero canónico de 07-C |
| Regalía | Cálculo, fuentes, historial, aprobación y PDF | Desembolso, tesorería y conciliación bancaria en 07-C |
| Participación en beneficios | Se mantiene diferenciada | Motor específico fuera de 07-B |
| Prestaciones/terminación | Se conserva el recorrido existente | No se compensa automáticamente contra regalía |
| Documentos | PDF de cálculo por snapshot | Política de almacenamiento privado persistente pendiente de infraestructura |
| PostgreSQL | Pruebas preparadas | Ejecutar concurrencia real en entorno aislado autorizado |

## Estados y permisos

Las vistas filtran siempre por empresa efectiva. Consulta, creación y adopción usan permisos Django separados. Los botones se ocultan cuando falta el permiso, pero la autorización se valida nuevamente en el endpoint. No se asignan roles ni permisos productivos en este pase.

## Pago anual

`total_pagado` y `pendiente_pago` están separados del derecho reconocido para conservar compatibilidad futura, pero 07-B no fabrica un pago. La vinculación íntegra con método/cuenta, referencia, soporte, actor, asiento y conciliación queda expresamente para 07-C.
