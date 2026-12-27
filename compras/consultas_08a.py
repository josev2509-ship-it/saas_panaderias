"""Pantallas de lectura sobre Compras y su auxiliar empresarial en Contabilidad."""
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.db.models import Exists, F, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from catalogos.models import MonedaEmpresa
from contabilidad.models import CompensacionP2P, FacturaProveedor, MovimientoCxP, OrdenPago
from conduces.decorators import modulo_requerido
from conduces.services import obtener_empresa_usuario
from documentos.services import obtener_documentos
from tesoreria.models import MovimientoTesoreria

from . import cartera as lectura
from .models import OrdenCompraEnterprise, Proveedor, RecepcionCompra


def pagina(request, plantilla, **context):
    status = context.pop("status_code", 200)
    return render(request, "compras/operacion/" + plantilla + ".html", context, status=status)


def origen(request, name, **params):
    url = reverse(name, kwargs=params)
    return url + ("?" + lectura.query(request, page=True) if request.GET else "")


def documentos(request, empresa, obj):
    if not request.user.has_perm("documentos.view_documento"):
        return ()
    return obtener_documentos(obj, empresa).filter(confidencial=False).order_by("-pk")


def dashboard(request):
    e = obtener_empresa_usuario(request)
    if not e or not any(request.user.has_perm(p) for p in (
        "compras.view_proveedor", "compras.view_solicitudcompra", "compras.view_ordencompraenterprise",
        "compras.view_recepcioncompra", lectura.VER_ORDEN, lectura.VER_CXP, lectura.VER_FACTURA,
    )):
        raise PermissionDenied
    u = request.user
    from .p2p_views import RESOURCES
    menu = [(key, label) for key, (model, label) in RESOURCES.items()
            if key in {"ofertas", "comparativos", "adjudicaciones", "wizards"}
            and u.has_perm(f"{model._meta.app_label}.view_{model._meta.model_name}")]
    invoices = lectura.facturas(e) if u.has_perm(lectura.VER_FACTURA) else None
    debts = lectura.cuentas(e) if u.has_perm(lectura.VER_CXP) else None
    return pagina(
        request, "inicio", empresa=e, menu=menu,
        recientes=invoices.order_by("-fecha", "-pk")[:6] if invoices is not None else None,
        totales=lectura.totales(debts.filter(saldo__gt=0)) if debts is not None else None,
        pendientes=debts.filter(saldo__gt=0).order_by("vence_el", "pk")[:5] if debts is not None else None,
        ver_cxp=debts is not None, ver_factura=invoices is not None,
    )


def panel_proveedor(request, empresa, proveedor):
    data = {"ver_cxp": request.user.has_perm(lectura.VER_CXP),
            "ver_factura": request.user.has_perm(lectura.VER_FACTURA)}
    if data["ver_factura"]:
        data["compras_recientes"] = lectura.facturas(empresa).filter(
            proveedor=proveedor).order_by("-fecha", "-pk")[:5]
    if data["ver_cxp"]:
        debts = lectura.cuentas(empresa).filter(proveedor=proveedor)
        rows = list(debts.order_by("-factura__fecha", "-pk").prefetch_related("movimientos")[:5])
        for item in rows:
            item.resumen = lectura.resumen(item)
        data.update(totales=lectura.totales(debts), cartera=rows,
                    ver_orden=request.user.has_perm(lectura.VER_ORDEN))
        if data["ver_orden"]:
            data["ordenes_pago"] = lectura.ordenes_pago(empresa).filter(
                solicitud__cuenta__proveedor=proveedor).order_by("-pk")[:5]
        data.update(historia_umpi(request, empresa, debts))
    return data


def historia_umpi(request, empresa, debts):
    if not request.user.has_perm("contabilidad.view_compensacionp2p"):
        return {}
    lines = lectura.lineas_umpi(empresa)
    result = lines.filter(cuenta_pagar__in=debts).order_by("-pk")
    return {"umpi": result[:12], "proveedor_umpi": debts.values_list("proveedor_id", flat=True).first()}


def listar_cxp(request):
    empresa = lectura.empresa_actual(request, lectura.VER_CXP)
    data = lectura.filtros(request)
    base = lectura.cuentas(empresa)
    qs = lectura.por_saldo(lectura.filtrar(base, data), data)
    page = lectura.pagina(request, qs.prefetch_related("movimientos"), data)
    for account in page:
        account.resumen = lectura.resumen(account)
        account.estado_saldo = lectura.estado_saldo(account)
    return pagina(
        request, "lista", pagina=page, totales=lectura.totales(qs), estados=base.order_by().values_list(
            "estado", flat=True).distinct().order_by("estado"),
        hay_datos=base.exists(), hoy=timezone.localdate(),
        **lectura.contexto_cartera(request, empresa, data),
    )


def detalle_cxp(request, pk):
    empresa = lectura.empresa_actual(request, lectura.VER_CXP)
    cuenta = get_object_or_404(lectura.cuentas(empresa), pk=pk)
    compensaciones = ()
    if request.user.has_perm("contabilidad.view_compensacionp2p"):
        compensaciones = cuenta.compensaciones.filter(empresa=empresa, moneda=cuenta.moneda).order_by("-pk")
    payments = ()
    if request.user.has_perm(lectura.VER_ORDEN):
        payments = aplicaciones(request, empresa, cuenta)
    return pagina(
        request, "cuenta", empresa=empresa, cuenta=cuenta, resumen=lectura.resumen(cuenta),
        estado_saldo=lectura.estado_saldo(cuenta), compensaciones=compensaciones, pagos=payments,
        volver=origen(request, "core:enterprise_cxp"), consulta_pagina=lectura.query(request, page=True),
        soportes=documentos(request, empresa, cuenta),
        **historia_umpi(request, empresa, lectura.cuentas(empresa).filter(pk=pk)),
    )


def aplicaciones(request, empresa, cuenta):
    from contabilidad.models import AplicacionPago
    return AplicacionPago.objects.filter(
        cuenta=cuenta, orden__in=lectura.ordenes_pago(empresa), orden__solicitud__cuenta=cuenta,
    ).select_related("orden").order_by("-pk")


def listar_facturas(request):
    e = lectura.empresa_actual(request, lectura.VER_FACTURA)
    data = lectura.filtros(request)
    base = lectura.facturas(e)
    if not request.user.has_perm(lectura.VER_CXP) and data["vence"] == "vencida":
        raise PermissionDenied
    qs = lectura.filtrar(base, data, factura=True)
    if request.user.has_perm(lectura.VER_CXP):
        safe = lectura.cuentas(e).filter(factura_id=OuterRef("pk"))
        qs = qs.filter(Q(cuenta_pagar__isnull=True) | Exists(safe)).select_related("cuenta_pagar")
        qs = lectura.por_saldo(qs, data, factura=True)
    elif data["pago"] or data["vence"] == "vencida":
        raise PermissionDenied
    page = lectura.pagina(request, qs, data, factura=True)
    if request.user.has_perm(lectura.VER_CXP):
        for invoice in page:
            invoice.estado_saldo = lectura.estado_saldo(getattr(invoice, "cuenta_pagar", None))
    return pagina(request, "lista", pagina=page, hay_datos=base.exists(), hoy=timezone.localdate(),
                  estados=base.order_by("estado").values_list("estado", flat=True).distinct(),
                  totales=lectura.totales(qs, "total"), **lectura.contexto_cartera(request, e, data, es_factura=True))


def detalle_factura(request, pk):
    e = lectura.empresa_actual(request, lectura.VER_FACTURA)
    invoice = get_object_or_404(lectura.facturas(e), pk=pk)
    account = lectura.cuentas(e).filter(factura=invoice).first() if request.user.has_perm(lectura.VER_CXP) else None
    return pagina(
        request, "factura", empresa=e, factura=invoice, cuenta=account, resumen=lectura.resumen(account) if account else None,
        estado_saldo=lectura.estado_saldo(account), lineas=invoice.detalles.order_by("pk"),
        orden=OrdenCompraEnterprise.objects.filter(empresa=e, pk=invoice.orden_id, proveedor=invoice.proveedor).first(),
        recepcion=RecepcionCompra.objects.filter(empresa=e, pk=invoice.recepcion_id, orden__empresa=e,
                                                 orden_id=invoice.orden_id).first(),
        volver=origen(request, "compras:p2p_recurso_lista", recurso="facturas"),
        soportes=documentos(request, e, invoice),
    )


def detalle_pago(request, pk):
    e = lectura.empresa_actual(request, lectura.VER_ORDEN)
    order = get_object_or_404(lectura.ordenes_pago(e), pk=pk)
    account = order.solicitud.cuenta
    applications = order.aplicaciones.filter(cuenta=account).order_by("pk")
    movement = MovimientoTesoreria.objects.filter(
        empresa=e, pk=order.movimiento_tesoreria_id, tipo="EGRESO",
        referencia__startswith=f"PAGO_PROVEEDOR:{order.pk}:",
    ).filter(Q(cuenta__empresa=e, cuenta__moneda=account.moneda, caja=None)
             | Q(caja__empresa=e, caja__moneda=account.moneda, cuenta=None)).first()
    return pagina(
        request, "pago", empresa=e, orden=order, cuenta=account, aplicaciones=applications,
        movimiento=movement, soportes=documentos(request, e, order),
        volver=origen(request, "compras:p2p_recurso_lista", recurso="pagos"),
        reversible=bool(movement and not movement.conciliado and order.estado in {"PAGADA", "PARCIAL"}
                        and applications.count() == 1 and request.user.has_perm("contabilidad.change_ordenpago")),
    )


def listar_pagos(request):
    from django.core.paginator import Paginator
    e = lectura.empresa_actual(request, lectura.VER_ORDEN)
    qs = lectura.ordenes_pago(e)
    q = request.GET.get("q", "").strip()[:120]
    state = request.GET.get("estado", "")
    history = qs.exists()
    if q:
        qs = qs.filter(Q(numero__icontains=q) | Q(solicitud__cuenta__factura__numero__icontains=q)
                       | Q(solicitud__cuenta__proveedor__razon_social__icontains=q) | Q(referencia__icontains=q))
    if state:
        qs = qs.filter(estado=state)
    return pagina(request, "pagos", empresa=e, q=q, estado=state, hay_datos=history,
                  pagina=Paginator(qs.order_by("-pk"), 25).get_page(request.GET.get("page")),
                  consulta=lectura.query(request, ("q", "estado")), consulta_pagina=lectura.query(
                      request, ("q", "estado"), page=True))
