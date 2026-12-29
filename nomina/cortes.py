"""Reconstrucción por fecha efectiva, no por estado actual ni fecha de captura."""
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import Q

from auditoria.models import EventoAuditoria
from contabilidad.models import AsientoContable
from contabilidad.reportes import movimientos_de_libro

ZERO = Decimal("0.00")


def fuentes_regalia(obligation):
    annual = obligation.regalia
    key = f"{obligation.empleado_id}:{annual.anio}"
    log = EventoAuditoria.objects.filter(
        empresa_id=obligation.empresa_id, modulo="nomina",
        content_type=ContentType.objects.get_for_model(obligation), object_id=obligation.pk,
        datos_nuevos__has_key="asiento",
    )
    adjustments = [row["asiento"] for row in log.values_list("datos_nuevos", flat=True)]
    origin = Q(origen_tipo="PROVISION_REGALIA", origen_id=key) | Q(
        origen_tipo="REGALIA_RECONOCIMIENTO", origen_id=str(obligation.pk),
        pk=obligation.asiento_reconocimiento_id,
    ) | Q(origen_tipo="AJUSTE_REGALIA", pk__in=adjustments)
    return AsientoContable.objects.filter(
        movimientos_de_libro(obligation.empresa), origin, empresa_id=obligation.empresa_id,
        moneda_id=obligation.moneda_id, diario__empresa_id=obligation.empresa_id,
        periodo__empresa_id=obligation.empresa_id,
    )


def cortes_regalia(obligation, fechas, *, bloquear=False):
    """El original y el reverso son hechos distintos. Los importes no se truncan a cero."""
    sources = fuentes_regalia(obligation).select_related("reversion__asiento_reversion").prefetch_related("lineas__cuenta")
    if bloquear:
        sources = sources.select_for_update(of=("self",))
    events = []
    for entry in sources.order_by("pk"):
        amount = entry.total_credito
        if entry.origen_tipo == "AJUSTE_REGALIA":
            # El sentido está en la línea del pasivo, no en el texto del ajuste.
            amount = sum((x.credito - x.debito for x in entry.lineas.all()
                          if x.cuenta.tipo == "PASIVO" and x.cuenta.empresa_id == obligation.empresa_id), ZERO)
        elif entry.origen_tipo == "REGALIA_RECONOCIMIENTO":
            amount = obligation.diferencia_reconocida
        events.append((entry.fecha, entry.pk, amount, ZERO))
        if entry.estado == "REVERSADO":
            reverse = entry.reversion.asiento_reversion
            events.append((reverse.fecha, reverse.pk, -amount, ZERO))
    payments = obligation.pagos.filter(empresa_id=obligation.empresa_id, moneda_id=obligation.moneda_id)
    posted = AsientoContable.objects.filter(
        movimientos_de_libro(obligation.empresa), empresa_id=obligation.empresa_id,
        moneda_id=obligation.moneda_id,
    )
    entries = {a.pk: a for a in posted.filter(
        Q(pk__in=payments.values("asiento_pago_id")) | Q(pk__in=payments.values("asiento_reverso_id"))
    )}
    for p in payments:
        original = entries.get(p.asiento_pago_id)
        if not original or original.fecha != p.fecha:
            raise ValidationError("El pago de regalía no concilia con su fecha contable.")
        events.append((original.fecha, original.pk, ZERO, p.monto))
        if p.estado == "REVERSADO":
            if p.asiento_reverso_id:
                reverse = entries.get(p.asiento_reverso_id)
                if not reverse or reverse.origen_tipo != "REVERSION" or reverse.origen_id != str(original.pk):
                    raise ValidationError("La contrapartida de regalía no concilia con el pago.")
                events.append((reverse.fecha, reverse.pk, ZERO, -p.monto))
            elif p.metodo == "MOVIMIENTO_EXISTENTE" and p.reversado_en:
                # Desvinculación, no un retorno del dinero al banco.
                from django.utils.timezone import localdate
                events.append((localdate(p.reversado_en), original.pk, ZERO, -p.monto))
            else:
                raise ValidationError("Reversión de regalía sin asiento de contrapartida.")
    rows = []
    events.sort()
    for day in sorted(set(fechas) | {event[0] for event in events}):
        debt = paid = ZERO
        for effective, _, amount, application in events:
            if effective <= day:
                debt += amount
                paid += application
        rows.append({"fecha": day, "reconocido": debt, "aplicado": paid, "saldo": debt - paid})
    return rows


def validar_cobertura(obligation, day, amount):
    rows = cortes_regalia(obligation, [day], bloquear=True)
    if rows[-1]["reconocido"] != obligation.importe_reconocido or rows[-1]["aplicado"] != obligation.importe_pagado:
        raise ValidationError("La regalía no concilia con el diario. Revise provisiones, ajustes y reversos.")
    # Una aplicación retroactiva tampoco puede consumir el respaldo de una ya registrada.
    if any(r["saldo"] < amount for r in rows if r["fecha"] >= day):
        raise ValidationError("Saldo contable insuficiente a la fecha de pago. Revise la provisión y sus aplicaciones.")
