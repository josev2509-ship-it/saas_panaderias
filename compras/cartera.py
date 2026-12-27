"""Lectura de obligaciones P2P. No cambia el aging ni reconstruye aplicaciones."""
from decimal import Decimal

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, F, Q, Sum
from catalogos.models import MonedaEmpresa
from .models import Proveedor
from django.utils import timezone

from contabilidad.models import CuentaPorPagarEnterprise, FacturaProveedor, OrdenPago
from conduces.services import obtener_empresa_usuario

VER_CXP = "contabilidad.view_cuentaporpagarenterprise"
VER_FACTURA = "contabilidad.view_facturaproveedor"
VER_ORDEN = "contabilidad.view_ordenpago"
PAGAR = "contabilidad.add_solicitudpago"
CERO = Decimal("0.00")
CERRADAS = ("PAGADA", "ANULADA", "CANCELADA")
PAGABLES = ("VALIDADA", "PARCIALMENTE_PAGADA", "VENCIDA")
FILTROS = ("q", "estado", "proveedor", "moneda", "pago", "desde", "hasta", "vence", "orden")


def empresa_actual(request, permiso):
    empresa = obtener_empresa_usuario(request)
    if not empresa or not request.user.has_perm(permiso):
        raise PermissionDenied
    return empresa


def facturas(empresa):
    return FacturaProveedor.objects.filter(
        empresa=empresa, proveedor__empresa=empresa, moneda__empresa=empresa,
    ).select_related("proveedor", "moneda__moneda")


def cuentas(empresa):
    return CuentaPorPagarEnterprise.objects.filter(
        empresa=empresa, proveedor__empresa=empresa, moneda__empresa=empresa,
        factura__empresa=empresa, factura__proveedor_id=F("proveedor_id"),
        factura__moneda_id=F("moneda_id"),
    ).select_related("proveedor", "factura", "moneda__moneda")


def ordenes_pago(empresa):
    return OrdenPago.objects.filter(
        empresa=empresa, solicitud__empresa=empresa, solicitud__cuenta__in=cuentas(empresa),
    ).select_related("solicitud__cuenta__factura", "solicitud__cuenta__proveedor",
                     "solicitud__cuenta__moneda__moneda")


def puede_pagar(cuenta):
    return (cuenta.saldo > 0 and not cuenta.bloqueada and cuenta.estado not in CERRADAS
            and cuenta.factura.estado in PAGABLES and cuenta.moneda.activa)


def con_empresa_umpi():
    # 06-B no está en el grafo de todas las instalaciones. Nunca deducir UMPI de un texto.
    try:
        return apps.get_model("contabilidad", "LineaAplicacionUMPI")
    except LookupError:
        return None


def lineas_umpi(empresa):
    model = con_empresa_umpi()
    if model is None:
        return None
    return model.objects.filter(
        aplicacion__empresa=empresa, cuenta_pagar__empresa=empresa,
        aplicacion__proveedor_id=F("cuenta_pagar__proveedor_id"),
        factura_proveedor_id=F("cuenta_pagar__factura_id"),
        aplicacion__cuenta_cobrar__empresa=empresa, aplicacion__cuenta_cobrar__moneda_id=F("moneda_id"),
        aplicacion__moneda_id=F("moneda_id"),
        moneda_id=F("cuenta_pagar__moneda_id"),
    ).select_related("aplicacion", "cuenta_pagar__moneda__moneda", "cuenta_pagar__moneda__moneda", "cuenta_pagar__factura", "compensacion")


def resumen(cuenta):
    """El libro de movimientos explica el saldo; nunca lo sustituye.

    El motor incorpora ND en monto_original. La factura conserva el documento.
    Los reversos se presentan aparte; no se filtra por el estado actual de la orden.
    """
    movs = sorted(cuenta.movimientos.all(), key=lambda m: (m.fecha, m.pk))
    original = cuenta.factura.total
    ajustes = pagos = compensaciones = otros = reversos = CERO
    inicio = None
    anterior = original
    alertas = []
    for mov in movs:
        if mov.tipo == "FACTURA":
            if inicio is not None or mov.saldo_anterior or mov.saldo_posterior != original:
                alertas.append("El alta de la deuda no coincide con el documento.")
            inicio = mov.pk
            continue
        if mov.saldo_anterior != anterior or mov.saldo_posterior - mov.saldo_anterior != mov.monto:
            alertas.append("Hay movimientos sin continuidad de saldo.")
        anterior = mov.saldo_posterior
        if mov.tipo == "PAGO":
            pagos -= mov.monto
        elif mov.tipo == "COMPENSACION":
            compensaciones -= mov.monto
        elif mov.tipo in {"RETENCION", "ANTICIPO"}:
            otros -= mov.monto
        elif mov.tipo.startswith("NOTA_"):
            ajustes += mov.monto
        elif mov.tipo.startswith("REVERSO_"):
            reversos += mov.monto
        else:
            alertas.append("Tipo de movimiento sin desglose verificado.")
    diferencia = original + ajustes - pagos - compensaciones - otros + reversos - cuenta.saldo
    if diferencia or anterior != cuenta.saldo:
        alertas.append("El desglose no concilia con el saldo registrado. Revisar el historial.")
    if cuenta.saldo < 0 or cuenta.estado in CERRADAS and cuenta.saldo:
        alertas.append("El estado registrado requiere revisión de saldo.")
    return {
        "original": original, "ajustes": ajustes, "pagos": pagos, "compensaciones": compensaciones,
        "otros": otros, "reversos": reversos, "saldo": cuenta.saldo, "diferencia": diferencia,
        "alertas": list(dict.fromkeys(alertas)), "movimientos": movs,
        "puede_pagar": puede_pagar(cuenta),
    }


def estado_saldo(cuenta):
    if not cuenta:
        return "Sin CxP"
    if cuenta.estado in ("ANULADA", "CANCELADA"):
        return cuenta.estado.title()
    if cuenta.bloqueada:
        return "Bloqueada"
    if cuenta.saldo == 0:
        return "Saldada"
    return cuenta.estado.replace("_", " ").title()


def filtros(request):
    return {k: request.GET.get(k, "").strip()[:120] for k in FILTROS}


def filtrar(qs, data, *, factura=False):
    from django.utils.dateparse import parse_date

    document = "" if factura else "factura__"
    if data["q"]:
        value = data["q"]
        qs = qs.filter(Q(proveedor__razon_social__icontains=value) | Q(proveedor__codigo__icontains=value)
                       | Q(proveedor__rnc_identificacion__icontains=value)
                       | Q(**{document+"numero__icontains": value}) | Q(**{document+"ncf__icontains": value}))
    for field in ("proveedor", "moneda"):
        value = data[field]
        if value:
            if not value.isascii() or not value.isdigit() or len(value) > 16:
                return qs.none()
            qs = qs.filter(**{field+"_id": value})
    if data["estado"]:
        qs = qs.filter(estado=data["estado"])
    for field, lookup in (("desde", "gte"), ("hasta", "lte")):
        if data[field]:
            try:
                date = parse_date(data[field])
            except ValueError:
                date = None
            if not date:
                return qs.none()
            qs = qs.filter(**{document+"fecha__"+lookup: date})
    if data["vence"] == "vencida":
        qs = qs.filter(vence_el__lt=timezone.localdate(), **({"cuenta_pagar__saldo__gt": 0} if factura else {"saldo__gt": 0}))
    elif data["vence"] == "sin":
        qs = qs.filter(vence_el__isnull=True)
    return qs


def por_saldo(qs, data, *, factura=False):
    prefix = "cuenta_pagar__" if factura else ""
    if data["pago"] in {"pendiente", "saldada"}:
        qs = qs.exclude(**{prefix+"estado__in": ("ANULADA", "CANCELADA")})
        qs = qs.filter(**{prefix+("saldo__gt" if data["pago"] == "pendiente" else "saldo"): 0})
    elif factura and data["pago"] == "sin":
        qs = qs.filter(cuenta_pagar__isnull=True)
    return qs


def pagina(request, qs, data, *, factura=False):
    order = {"fecha": "fecha" if factura else "factura__fecha", "documento": "numero" if factura else "factura__numero",
             "proveedor": "proveedor__razon_social", "vence": "vence_el"}
    key = data.get("orden") or ("-fecha" if factura else "vence")
    column = order.get(key.lstrip("-"), "vence_el")
    if key.startswith("-"):
        column = "-" + column
    return Paginator(qs.order_by(column, "pk"), 25).get_page(request.GET.get("page"))


def query(request, fields=FILTROS, *, page=False):
    allowed = (*fields, "page") if page else fields

    from urllib.parse import urlencode
    return urlencode({k: request.GET[k][:120] for k in allowed if request.GET.get(k)})


def totales(qs, campo="saldo"):
    return qs.order_by().values("moneda__moneda__codigo").annotate(
        importe=Sum(campo), documentos=Count("pk"),
    ).order_by("moneda__moneda__codigo")


def contexto_cartera(request, empresa, data, *, es_factura=False):
    return {
        "empresa": empresa, "filtros": data, "consulta": query(request),
        "consulta_pagina": query(request, page=True),
        "monedas": MonedaEmpresa.objects.filter(empresa=empresa).select_related("moneda"),
        "proveedores": Proveedor.objects.filter(empresa=empresa).order_by("razon_social", "pk"),
        "puede_pagar": request.user.has_perm(PAGAR),
        "ver_cxp": request.user.has_perm(VER_CXP),
        "ver_factura": request.user.has_perm(VER_FACTURA),
        "ver_orden": request.user.has_perm(VER_ORDEN),
        "es_factura": es_factura,
    }
