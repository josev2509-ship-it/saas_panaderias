from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Sum
from django.http import Http404

from comercial.models import FacturaVenta

VIGENTES = ("APROBADA", "EMITIDA")


@dataclass(frozen=True)
class ResumenFinancieroFactura:
    importe_original: Decimal
    notas_credito: Decimal
    notas_debito: Decimal
    importe_ajustado: Decimal
    cobros_aplicados: Decimal
    saldo_cxc: Decimal


def resumen_financiero_factura(*, empresa, factura_id):
    try:
        factura = (FacturaVenta.objects.filter(empresa=empresa)
            .select_related("cliente", "cuenta_cobrar", "moneda")
            .prefetch_related("detalles", "historial", "cuenta_cobrar__movimientos", "cuenta_cobrar__aplicaciones__recibo")
            .get(pk=factura_id))
    except FacturaVenta.DoesNotExist as exc:
        raise Http404 from exc
    creditos = factura.notacreditoventa_set.filter(estado__in=VIGENTES).aggregate(total=Sum("total"))["total"] or Decimal("0")
    debitos = factura.notadebitoventa_set.filter(estado__in=VIGENTES).aggregate(total=Sum("total"))["total"] or Decimal("0")
    cobros = factura.cuenta_cobrar.aplicaciones.filter(revertida=False).aggregate(total=Sum("monto"))["total"] or Decimal("0")
    return factura, ResumenFinancieroFactura(factura.total, creditos, debitos, factura.total + debitos - creditos, cobros, factura.cuenta_cobrar.saldo)


def historial_financiero_factura(factura):
    eventos = [{"fecha": x.fecha, "tipo": "FACTURA", "referencia": f"{x.estado_anterior} → {x.estado_nuevo}", "monto": None} for x in factura.historial.all()]
    eventos += [{"fecha": x.fecha, "tipo": x.get_tipo_display(), "referencia": x.referencia, "monto": x.monto} for x in factura.cuenta_cobrar.movimientos.all()]
    for notas, tipo in ((factura.notacreditoventa_set.all(), "NOTA DE CRÉDITO"), (factura.notadebitoventa_set.all(), "NOTA DE DÉBITO")):
        eventos += [{"fecha": x.creado_en, "tipo": tipo, "referencia": x.numero, "monto": x.total} for x in notas]
    try: cesion = factura.cuenta_cobrar.cesion_factoring
    except Exception: cesion = None
    if cesion:
        eventos.append({"fecha": cesion.creado_en, "tipo": "FACTORING", "referencia": cesion.numero, "monto": cesion.monto_cedido})
        eventos += [{"fecha": x.fecha, "tipo": f"FACTORING · {x.tipo}", "referencia": getattr(x, "referencia", ""), "monto": x.monto} for x in cesion.movimientos.all()]
    return sorted(eventos, key=lambda x: x["fecha"], reverse=True), cesion
