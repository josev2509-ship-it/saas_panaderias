# Notas de crédito y débito: operación segura

## Facturas totalmente pagadas

La emisión de una nota de crédito permanece bloqueada cuando su importe supera el saldo pendiente. El sistema no crea automáticamente reembolsos ni saldos a favor. Una implementación futura deberá incorporar un submayor de créditos del cliente, autorización de reembolso, integración con tesorería y contabilidad, conciliación e idempotencia antes de levantar este bloqueo.

## Anulación interna y tratamiento fiscal

La ejecución aprobada anula el efecto interno mediante un movimiento compensatorio de CxC y, cuando existe, un asiento contable de reversión. El NCF original y el NCF modificado se conservan y el comprobante consumido nunca vuelve a estar disponible.

`PENDIENTE_GESTION_FISCAL` significa que la reversión interna fue registrada, pero la actuación fiscal ante DGII todavía debe realizarse y confirmarse por el mecanismo autorizado. El estado interno `ANULADA` no representa por sí mismo transmisión, recepción ni aceptación de un e-CF.

Una nota de débito con pagos posteriores no puede revertirse si el resultado produciría saldo negativo. Ese caso requiere previamente un flujo completo de reembolso o saldo a favor.
