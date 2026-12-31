from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Sum
from django.http import Http404

from comercial.models import CesionFactoring, CuentaPorCobrar, FacturaVenta

VIGENTES = ("APROBADA", "EMITIDA")


@dataclass(frozen=True)
class ResumenFinancieroFactura:
    importe_original: Decimal
    notas_credito: Decimal
    notas_debito: Decimal
    importe_ajustado: Decimal
    cobros_aplicados: Decimal
    compensaciones_aplicadas: Decimal
    otros_ajustes: Decimal
    saldo_cxc: Decimal
    origen: str
    moneda: object


@dataclass(frozen=True)
class ResumenFactoring:
    depositos_registrados: Decimal
    anticipo_recibido: Decimal
    anticipo_pendiente: Decimal
    depositos_posteriores: Decimal
    porcentaje_equivalente: Decimal


def resumen_financiero_cuenta(cuenta):
    """Devuelve la lectura canónica de una CxC sin modificar sus saldos."""
    if not isinstance(cuenta, CuentaPorCobrar):
        raise TypeError("Se requiere una CuentaPorCobrar.")

    documento = cuenta.documento
    original = Decimal(documento.total)
    creditos = debitos = Decimal("0")
    if cuenta.factura_id:
        creditos = (
            cuenta.factura.notacreditoventa_set.filter(estado__in=VIGENTES)
            .aggregate(total=Sum("total"))["total"]
            or Decimal("0")
        )
        debitos = (
            cuenta.factura.notadebitoventa_set.filter(estado__in=VIGENTES)
            .aggregate(total=Sum("total"))["total"]
            or Decimal("0")
        )

    aplicaciones = cuenta.aplicaciones.filter(revertida=False)
    cobros = (
        aplicaciones.exclude(recibo__metodo="COMPENSACION")
        .aggregate(total=Sum("monto"))["total"]
        or Decimal("0")
    )
    compensaciones_cobro = (
        aplicaciones.filter(recibo__metodo="COMPENSACION")
        .aggregate(total=Sum("monto"))["total"]
        or Decimal("0")
    )
    from contabilidad.models import CompensacionP2P
    compensaciones_umpi = (
        CompensacionP2P.objects.filter(
            empresa=cuenta.empresa,
            cuenta_cobrar_id=cuenta.pk,
            estado="APLICADA",
        ).aggregate(total=Sum("monto"))["total"]
        or Decimal("0")
    )
    compensaciones = compensaciones_cobro + compensaciones_umpi
    ajustado = original + debitos - creditos
    saldo = Decimal(cuenta.saldo)
    otros = ajustado - cobros - compensaciones - saldo
    return ResumenFinancieroFactura(
        importe_original=original,
        notas_credito=creditos,
        notas_debito=debitos,
        importe_ajustado=ajustado,
        cobros_aplicados=cobros,
        compensaciones_aplicadas=compensaciones,
        otros_ajustes=otros,
        saldo_cxc=saldo,
        origen=cuenta.origen,
        moneda=cuenta.moneda,
    )


def resumen_factoring(cesion):
    from comercial.application.factoring_settlement import calcular_cuadre_factoring

    return calcular_cuadre_factoring(cesion)


def resumen_financiero_factura(*, empresa, factura_id):
    try:
        factura = (FacturaVenta.objects.filter(empresa=empresa)
            .select_related("cliente", "cuenta_cobrar", "moneda", "moneda__moneda")
            .prefetch_related("detalles", "historial", "cuenta_cobrar__movimientos", "cuenta_cobrar__aplicaciones__recibo")
            .get(pk=factura_id))
    except FacturaVenta.DoesNotExist as exc:
        raise Http404 from exc
    return factura, resumen_financiero_cuenta(factura.cuenta_cobrar)


def historial_financiero_cuenta(cuenta):
    from contabilidad.models import CompensacionP2P

    aplicaciones = {
        aplicacion.recibo.numero: aplicacion
        for aplicacion in cuenta.aplicaciones.select_related("recibo").all()
    }
    eventos = []
    compensaciones = {
        item.numero: item
        for item in CompensacionP2P.objects.filter(
            empresa=cuenta.empresa, cuenta_cobrar_id=cuenta.pk
        )
    }
    if cuenta.factura_id:
        factura = cuenta.factura
        eventos.extend(
            {
                "fecha": item.fecha,
                "tipo": "FACTURA",
                "referencia": f"{item.estado_anterior} → {item.estado_nuevo}",
                "monto": None,
            }
            for item in factura.historial.all()
        )
        for notas, tipo in (
            (factura.notacreditoventa_set.all(), "NOTA DE CRÉDITO"),
            (factura.notadebitoventa_set.all(), "NOTA DE DÉBITO"),
        ):
            eventos.extend(
                {
                    "fecha": nota.creado_en,
                    "tipo": tipo,
                    "referencia": f"{nota.numero} · {nota.get_estado_display()}",
                    "monto": nota.total,
                }
                for nota in notas
            )

    for movimiento in cuenta.movimientos.all():
        tipo = movimiento.get_tipo_display()
        aplicacion = aplicaciones.get(movimiento.referencia)
        if aplicacion:
            tipo = f"{tipo} · {aplicacion.recibo.get_metodo_display()}"
            if aplicacion.revertida:
                tipo = f"{tipo} · Revertido"
        compensacion = compensaciones.get(movimiento.referencia)
        if compensacion:
            tipo = f"COMPENSACIÓN A PROVEEDORES · {compensacion.get_estado_display()}"
        eventos.append(
            {
                "fecha": movimiento.fecha,
                "tipo": tipo,
                "referencia": movimiento.referencia,
                "monto": movimiento.monto,
            }
        )

    for aplicacion_umpi in cuenta.aplicaciones_umpi.all():
        eventos.append(
            {
                "fecha": aplicacion_umpi.creado_en,
                "tipo": f"PROPUESTA DE PROVEEDORES · {aplicacion_umpi.get_estado_display()}",
                "referencia": aplicacion_umpi.referencia,
                "monto": aplicacion_umpi.total_propuesto,
            }
        )

    try:
        cesion = cuenta.cesion_factoring
    except CesionFactoring.DoesNotExist:
        cesion = None
    if cesion:
        eventos.append(
            {
                "fecha": cesion.creado_en,
                "tipo": "FACTORING · ACUERDO",
                "referencia": cesion.numero,
                "monto": cesion.monto_cedido,
            }
        )
        eventos.extend(
            {
                "fecha": movimiento.fecha,
                "fecha_efectiva": movimiento.fecha_efectiva,
                "fecha_pendiente": movimiento.fecha_efectiva is None,
                "tipo": f"FACTORING · {movimiento.tipo}",
                "referencia": movimiento.referencia,
                "monto": movimiento.monto,
            }
            for movimiento in cesion.movimientos.all()
        )
    return sorted(eventos, key=lambda item: item["fecha"], reverse=True), cesion


def historial_financiero_factura(factura):
    return historial_financiero_cuenta(factura.cuenta_cobrar)
