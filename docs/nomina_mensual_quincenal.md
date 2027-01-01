# Salario mensual con pago quincenal

## Convención funcional de reparto

La base contractual se registra como mensual completa. La frecuencia de pago y la periodicidad del período son datos distintos.

Para un ciclo mensual completo, sin prorrateos ni cambio salarial:

- `Q1 = mensual / 2`, redondeada a centavos con `ROUND_HALF_UP`.
- `Q2 = mensual - Q1`.

La versión persistida es `MENSUAL_QUINCENAL_V1`. Es una convención funcional determinista del ERP, no una regla legal.

| Mensual | Q1 | Q2 |
|---:|---:|---:|
| 30,000.00 | 15,000.00 | 15,000.00 |
| 30,000.01 | 15,000.01 | 15,000.00 |
| 30,000.03 | 15,000.02 | 15,000.01 |

Q1 y Q2 se obtienen de la misma `ReferenciaSalarioCiclo`. El orden de cálculo no cambia el resultado. Bonos, horas extra, préstamos, deducciones o netos de una quincena no se usan para calcular la otra.

## Calendario

Cada período quincenal ordinario identifica:

- ciclo mensual y número de quincena;
- rango de devengo;
- corte de novedades;
- fecha prevista de pago;
- fecha efectiva, cuando posteriormente exista evidencia de pago;
- versión del calendario.

La fecha prevista no acredita un pago. El calendario real de JAR no se configura en esta implementación. Las pruebas utilizan explícitamente 1–15 y 16–último día del mes, incluidos meses de 28, 29, 30 y 31 días.

## Históricos y cambios

La primera quincena calculada congela salario, frecuencias, moneda, calendario, contrato aplicable y versión de reparto para el ciclo. Si el maestro cambia antes de la segunda quincena, el caso queda en revisión; no se mezclan bases.

Nóminas aprobadas, cerradas o pagadas no se recalculan. Un histórico sin datos suficientes no se reconstruye multiplicando por dos ni usando el salario actual. Las diferencias históricas permanecen visibles para revisión.

## Incidencias sin política confirmada

Ingreso o salida dentro del período, ausencias, contratos solapados y cambios salariales bloquean únicamente al empleado afectado. Los demás empleados pueden calcularse, pero la nómina mantiene `requiere_revision` y no puede aprobarse.

No se inventan divisores diarios ni reglas de proporcionalidad. Esas decisiones deben confirmarse antes de aprobar casos parciales.

## Efectos y límites

- Recalcular un borrador reemplaza líneas provisionales sin duplicarlas.
- Consultar o descargar PDF no crea recibos, pagos, asientos ni numeraciones.
- Descuentos, cuotas y préstamos se completarán en el PASE 07-B.
- Estados, contabilización, registro efectivo de pagos y documentos definitivos corresponden al PASE 07-C.
- La suma exacta del salario ordinario no certifica por sí sola la conciliación mensual de ISR/TSS de variables.
- La garantía de concurrencia de la referencia salarial requiere PostgreSQL aislado.
