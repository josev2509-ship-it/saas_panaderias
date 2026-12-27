# SASTRE ERP — Cierre técnico del PASE 07-C



**Fecha:** 22 de diciembre de 2026

**Rama:** `codex/nomina-pagos-contabilidad`

**Estado:** GO técnico local / NO-GO producción



## 1. Alcance implementado



El PASE 07-C incorpora:



- Reconocimiento contable de obligaciones de nómina y regalía.

- Separación de importes reconocidos, pagados y pendientes.

- Registro de pagos parciales y completos.

- Integración con Tesorería y Contabilidad.

- Prevención de pagos duplicados mediante idempotencia.

- Reversión compensatoria de pagos y asientos.

- Conciliación y desconciliación bancaria.

- Control de provisiones existentes de regalía.

- Permisos, auditoría y documentos privados.

- Migración `0010` y nuevas interfaces de pagos.




## 2. Commits locales

| Commit | Descripción |
|---|---|
| `0b1849c` | Implementación de pagos, contabilidad y conciliación |
| `0ee15e2` | Pruebas financieras y de concurrencia |
| `0673501` | Documentación inicial del cierre técnico |
| `6961248` | Corrección de bloqueo PostgreSQL en registro de pagos |
| `66e4e6e` | Compatibilidad PostgreSQL en reconocimiento, pagos y contabilidad |

Los cinco commits están registrados localmente en la rama `codex/nomina-pagos-contabilidad`.

No se realizó push, merge ni despliegue.

## 3. Validaciones realizadas

| Validación | Resultado |
|---|---|
| `python manage.py check` | Aprobada |
| `makemigrations --check --dry-run` | Sin cambios, en validación inicial |
| `git diff --cached --check` | Aprobada |
| Regresión SQLite inicial | 234 pruebas: 230 aprobadas, 4 omitidas |
| Migración 0010 | Prueba específica aprobada |
| Concurrencia PostgreSQL PASE 07-B | 4 de 4 aprobadas |
| Pruebas financieras PostgreSQL PASE 07-C | 22 de 22 aprobadas |
| Regresión integral PostgreSQL | 238 de 238 aprobadas |
| Compilación Python de archivos modificados | Aprobada |

Las pruebas específicas forman parte de diferentes ejecuciones y pueden solaparse con la regresión integral. No deben sumarse como pruebas independientes.

### 3.1. Incidencias PostgreSQL corregidas

Durante la validación se identificaron consultas que combinaban `select_for_update()` con relaciones opcionales.

Se limitó el bloqueo a la fila principal mediante `select_for_update(of=("self",))` en las operaciones correspondientes.

También se ajustó una prueba para garantizar explícitamente la coincidencia de identificadores numéricos entre registros de nómina y regalía.

Después de las correcciones, la regresión integral de 238 pruebas finalizó sin fallos.

### 3.2. Entorno de pruebas

- Motor: PostgreSQL 17.
- Base de pruebas aislada: `sastre_nomina_ci_07c`.
- Ejecución mediante Django Test Runner.
- Base temporal eliminada al finalizar.
- Sin ejecución de migraciones sobre producción.

## 4. Validaciones pendientes

Aunque las pruebas locales finalizaron satisfactoriamente, quedan pendientes:

1. Repetir las verificaciones de sistema y migraciones después de las correcciones.
2. Revisar los cambios finales de código y documentación.
3. Validar el procedimiento de despliegue en un entorno autorizado.
4. Confirmar respaldo, reversibilidad y monitoreo de operaciones financieras.
5. Obtener la autorización correspondiente antes de cualquier liberación.

## 5. Restricciones

- No ejecutar migraciones sobre producción sin autorización.
- No realizar push, merge ni despliegue sin autorización.
- No modificar archivos ajenos al PASE 07-C.
- No interpretar las pruebas locales como autorización automática para producción.

## 6. Dictamen

**GO técnico local:** las pruebas de concurrencia, las pruebas financieras y la regresión integral PostgreSQL finalizaron satisfactoriamente.

**NO-GO producción:** quedan pendientes los controles formales de liberación, la revisión final y la autorización de despliegue.

Este documento registra las evidencias observadas al 22 de diciembre de 2026 y no sustituye la aprobación formal de una puesta en producción.

## 7. Revisión de continuidad después de la integración manual

El resultado de 238 casos de la sección 3 pertenece al cierre anterior. No es el resultado de esta revisión.
La revisión parte de `30949bb` en `codex/revision-nomina-07c`. El árbol se contrastó antes de editar:

- `git range-diff 947ca32~4..dd010df origin/main..30949bb` mostró diez parches equivalentes, entre ellos los de 07-B y 07-C. Los SHA originales `5da8e77` y `947ca32` siguen en sus ramas originales; no son ancestros directos de esta integración.
- El cambio adicional manual adaptó tres dependencias al grafo efectivo de Conduces 0048. No se trasladaron módulos de otras ramas. No hubo bajas de archivos frente a la base de integración. No se reescribieron migraciones en esta revisión.
- La hoja local de Nómina es 0010 y requiere Nómina 0009, RRHH 0009 y Conduces 0048. Revisar el grafo de cualquier destino que ya tenga una variante de esas dependencias antes de integrar. Esta revisión no autoriza ejecutar migraciones fuera del entorno de prueba.

### Eventos y efectos

| Hecho | Qué queda registrado | Qué no hace |
|---|---|---|
| Calcular / revisar | Propuestas, versión de parámetros, importes y fuentes por empleado | No mueve dinero ni aplica definitivamente la cuota |
| Aprobar | Valida incidencias y versión al adquirir los bloqueos. Conserva el resultado y sus fuentes | No acredita el pago |
| Cerrar cálculo | CERRADA consolida las cuotas y aplicaciones de 07-B por los servicios de cierre. Se mantienen la identidad mensual y los tramos Q1/Q2 | No equivale a pago, conciliación ni remesa a terceros. Admite pagos pendientes |
| Reconocer | Una obligación por detalle aprobado o por derecho anual. Débitos y créditos separados con reglas por empresa; incidencia si no puede reconocerse | No recalcula ni desembolsa. Neto cero: sin egreso. Negativo: revisión |
| Registrar o asociar | Un pago efectivo, aplicación a Tesorería, asiento e historial. Un egreso existente requiere asiento previo conciliable, cupo, fecha, moneda y empresa compatibles | Sin nuevo egreso/asiento por asociación. El parcial no distribuye ni vuelve a descontar cuotas |
| Ajustar regalía | Derecho vigente y asiento por la diferencia, referencia de autorización, actor y motivo. La instantánea anual aprobada queda intacta | No edita el pago ni crea descuentos por exceso |
| Conciliar / desconciliar | Asociación bancaria documentada o desvinculación motivada en borrador | No cambia el monto pagado. No equivale a reintegro bancario |
| Reversar | Una compensación de los efectos propios o liberación de la aplicación externa. Conserva original, motivo y actor | No altera el derecho ni repone principal de préstamos. Se bloquea si hay conciliación o período cerrado |
| Archivar / consultar | Volante aprobado y comprobante de pago separados, generación explícita y hash. Descarga privada por empresa y permiso | Consultar no emite, no sustituye históricos y no acredita la devolución de fondos |

Ejemplos sintéticos verificados: 10,000 brutos − 1,000 deducciones = 9,000 netos; con aportes patronales de 2,000, asiento balanceado de 12,000. Pagos 4,000 y 5,000: saldo 5,000 y después cero. Regalía 30,000, provisión 24,000: diferencia 6,000; pagos 10,000 y 20,000, reversar el segundo deja 20,000 pendientes. Si se rectifica a 25,000 después de pagar 30,000, saldo −5,000 e incidencia. El derecho original, el movimiento y el pago no se reescriben.

La revisión del detalle de pago compara pagos efectivos, origen y estado del asiento, montos, vínculos de las aplicaciones, saldo, detalle y descuentos no definitivos. Es un diagnóstico interno de lectura, **no** reconcilia el banco ni autoriza subsanar diferencias. El mapeo `PAGO_REGALIA` debe configurarse por empresa; no se deduce del pasivo ordinario. No usar las cuentas sintéticas del fixture como plan real.

### Acceso mínimo a validar por empresa

| Función | Permiso del recorrido (más los controles de servicios encadenados) |
|---|---|
| Consultar cálculo / derecho / pago | `nomina.view_nomina`, `view_regaliapascual`, `view_pagonomina` según recurso |
| Calcular y cambiar de estado | `nomina.add_nomina` o `change_nomina` según la acción; no se creó una segregación preparador/aprobador obligatoria |
| Reconocer | `nomina.reconocer_obligacion_pago`, consulta de obligación y autorización contable |
| Rectificar derecho anual | Cambio de regalía, reconocimiento y `contabilidad.contabilizar_asiento` |
| Pagar / vincular egreso | Registro de pago; asociar exige además `nomina.asociar_pago_nomina` en la interfaz |
| Conciliar / deshacer | `nomina.conciliar_pago_nomina` y reglas del servicio de Tesorería |
| Reversar | `nomina.revertir_pago_nomina` y controles canónicos de Tesorería y Contabilidad |
| Comprobantes | `nomina.generar_comprobante_pago_nomina` para emitir y `view_pagonomina` para consultar; volante archivado mediante acción explícita |

La matriz no asigna permisos. El endpoint no sustituye las autorizaciones del servicio ni el contexto de empresa. Verificar en un entorno autorizado los permisos reales, períodos, cuentas de nómina, aportes, pasivos de terceros, provisión y ajustes.

### Continuidad y riesgos

El adaptador DGII reconoce la discrepancia conocida de un centavo en los techos 416,220 y 624,329, conserva evidencia y remite a revisión. No se alteraron las bases de excedente, el catálogo ni las tasas. La prueba usa evidencia sintética, no consulta contribuyentes. TSS y DGII conservan sus adaptadores; las otras fuentes siguen bajo control manual.

En PostgreSQL: las cuatro carreras previas cubren referencia salarial compartida, obligación mensual Q1/Q2, reserva de cuota y adopción única. Se añadió adopción frente a aprobación. Los seis casos de pagos cubren saldo insuficiente concurrente, misma clave, cupo de un egreso preexistente, derecho anual, pago frente a reversión y fallo de contabilización con rollback. Algunos aíslan la llamada contable con un doble; los bloqueos, aplicaciones y transacciones son reales. La suite de integración contable usa el servicio real.

El almacenamiento duradero privado fuera de la máquina de pruebas, la asignación efectiva de roles y las garantías PostgreSQL de otros módulos no quedan acreditados por estos resultados. UMPI con factoring activo y terceros sigue fuera del pase. Un egreso sin asiento previo, un histórico sin evidencia o una cuenta sin mapeo se bloquean, no se reconstruyen por inferencia. No se ha implantado un canal bancario ni una política automática de recuperación de excesos.

## 8. Resultado repetido sobre la integración local

Base 30949bb. Código `a2a6a51`, pruebas y evidencia de interfaz `56a4071`.
Los dos resultados históricos (238 y los reintentos intermedios) no se suman a esta tabla.
Django sobre PostgreSQL local 17.12, bases desechables en loopback, credenciales efímeras, datos ficticios. Ninguna conexión a producción. Pruebas sin configuración de correo externo.

| Ejecución | Descubiertas | Ejecutadas | OK | Fallidas | Errores | Omitidas / no ejecutadas |
|---|---:|---:|---:|---:|---:|---:|
| Regresión PG con migraciones reales | 256 | 256 | 256 | 0 | 0 | 0 |
| ↳ Nómina | 110 | 110 | 110 | 0 | 0 | 0 |
| ↳ RRHH | 48 | 48 | 48 | 0 | 0 | 0 |
| ↳ Tesorería | 21 | 21 | 21 | 0 | 0 | 0 |
| ↳ Contabilidad | 61 | 61 | 61 | 0 | 0 | 0 |
| ↳ Documentos | 16 | 16 | 16 | 0 | 0 | 0 |
| Repetición focal final PG (esquema de modelos) | 38 | 38 | 38 | 0 | 0 | 0 |
| Depuración de pagos en SQLite en memoria, sin migraciones | 26 | 26 | 26 | 0 | 0 | 0 |

La ejecución completa arrancó antes del último refuerzo de método/soporte histórico y los últimos rótulos del formulario. No fue una corrida de 257 casos. La focal definitiva cubre 27 de pagos y asientos, 6 de transacciones de pago y 5 de concurrencia de ciclos: repite 37 nombres y añade uno (instrumento incompatible o evidencia histórica ausente). Son **257 identificadores distintos** entre las dos ejecuciones PostgreSQL. SQLite no certifica concurrencia y no añade casos. Los errores de conexión intermedios se reprodujeron al cerrar por segunda vez la respuesta de descarga durante el TestCase. Se consume el flujo y solo se cierra si sigue abierto; no se modificó el contrato de la transacción para esconder el error.

Comandos Django, únicamente con conexión sintética aislada y almacenamiento local temporal:

```text
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test nomina rrhh tesoreria contabilidad documentos --verbosity 2 --noinput
python manage.py test nomina.test_payments_accounting nomina.test_payments_postgresql nomina.tests_payroll_postgresql --verbosity 2 --noinput
git diff --check
```

Se validaron el esquema desde cero y la actualización en las pruebas de 0006 y 0010. El caso de 0009 → 0010 usa una nómina pagada sin aplicaciones y conserva el neto sin crear pagos. No es una prueba de todas las variantes de respaldo histórico, datos contables preexistentes, ni de un cambio desde otra rama que ya ejecutara 0049. La batería focal rápida sincroniza los modelos directamente sin volver a probar el grafo. Ningún cambio adicional de esquema fue detectado por Django.

Pantallas: detalle de empleado, registro de pago, rechazo por sobrepago, pago con historial y regalía. HTML sintético (sin formularios activos, scripts ni tokens) en `.codex_tmp/evidencia07c_cierre/revision.html`; firma del contenido en el LEEME local. Revisión en Chrome, escritorio 1280 y móvil 390×844, con desplazamiento. Se separó la fecha de calendario del último desembolso. La cuenta se muestra mediante el banco y número enmascarado. No equivale a homologación de todo el portal ni del almacenamiento externo.

| Área | Dictamen local |
|---|---|
| Estados, pagos ordinarios, conciliación y reversión | Pruebas aprobadas para los recorridos descritos, sin transferencia bancaria externa |
| Contabilidad y regalía | Aprobadas con reglas sintéticas; bloqueantes si faltan mapeo o período autorizado. Excesos requieren intervención humana |
| Documentos | Acceso y reintento verificados en almacenamiento temporal; falta validar persistencia, privacidad del backend real y restauración de objetos |
| Interfaz | Recorridos sintéticos revisados; no se certifica la interacción en un dispositivo físico |
| PostgreSQL | Esquema limpio, históricos indicados y 11 pruebas específicas de carreras y rollback superadas. No extiende resultados a otros módulos |

Referencias para contrastar el conflicto: [tabla general DGII](https://www.dgii.gov.do/cicloContribuyente/obligacionesTributarias/principalesImpuestos/Paginas/impuestoSobreRenta.aspx) y [resolución 2026, apartado quinto](https://www.dgii.gov.do/legislacion/resoluciones/Documents/DDG-%20AR1-2026-00001.pdf). La revisión fiscal se remite a una decisión autorizada. Producción permanece NO-GO.
