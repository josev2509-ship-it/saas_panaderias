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
