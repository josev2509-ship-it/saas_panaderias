from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, render
from django.db.models import Count,Q,Sum
from django.utils import timezone

from conduces.decorators import modulo_requerido
from conduces.services import obtener_empresa_usuario
from contabilidad.models import (AnticipoProveedor,CertificadoRetencionProveedor,CompensacionP2P,
 CuentaPorPagarEnterprise, FacturaProveedor, OrdenPago,RetencionProveedor)
from documentos.services import obtener_documentos

from . import consultas_08a as bandeja
from .models import (AdjudicacionCompra, ComparativoCompra, DevolucionCompra,WizardSession,
                     OfertaProveedor, OrdenCompraEnterprise, Proveedor, RecepcionCompra)

RESOURCES={"ofertas":(OfertaProveedor,"Ofertas"),"comparativos":(ComparativoCompra,"Comparativos"),"adjudicaciones":(AdjudicacionCompra,"Adjudicaciones"),"ordenes":(OrdenCompraEnterprise,"Órdenes de compra"),"recepciones":(RecepcionCompra,"Recepciones"),"devoluciones":(DevolucionCompra,"Devoluciones"),"facturas":(FacturaProveedor,"Facturas de proveedor"),"cxp":(CuentaPorPagarEnterprise,"Cuentas por pagar"),"pagos":(OrdenPago,"Pagos"),"proveedores":(Proveedor,"Proveedores")}

RESOURCES.update({"compensaciones":(CompensacionP2P,"Compensaciones"),"anticipos":(AnticipoProveedor,"Anticipos"),"retenciones":(RetencionProveedor,"Retenciones"),"wizards":(WizardSession,"Wizards P2P")})

@login_required
@modulo_requerido("modulo_compras")
def dashboard(request):
    return bandeja.dashboard(request)

@login_required
@modulo_requerido("modulo_compras")
def lista(request,recurso):
    if recurso == "proveedores":
        from .views import lista as proveedores
        return proveedores(request)
    if recurso == "facturas":
        return bandeja.listar_facturas(request)
    if recurso == "cxp":
        return bandeja.listar_cxp(request)
    if recurso == "pagos":
        return bandeja.listar_pagos(request)
    if recurso not in RESOURCES:raise PermissionDenied
    model,titulo=RESOURCES[recurso];empresa=obtener_empresa_usuario(request);qs=model.objects.filter(empresa=empresa).order_by("-pk");estado=request.GET.get("estado","").strip()
    if recurso in {"ordenes", "recepciones", "solicitudes-pago"} and not request.user.has_perm(
        f"{model._meta.app_label}.view_{model._meta.model_name}"
    ):
        raise PermissionDenied
    if estado and any(f.name=="estado" for f in model._meta.fields):qs=qs.filter(estado=estado)
    return render(request,"compras/p2p/recurso_lista.html",{"pagina":Paginator(qs,50).get_page(request.GET.get("page")),"titulo":titulo,"recurso":recurso,"estado":estado})

@login_required
@modulo_requerido("modulo_compras")
def detalle(request,recurso,pk):
    if recurso == "proveedores":
        from .views import detalle as proveedor
        return proveedor(request, pk)
    if recurso == "facturas":
        return bandeja.detalle_factura(request, pk)
    if recurso == "cxp":
        return bandeja.detalle_cxp(request, pk)
    if recurso == "pagos":
        return bandeja.detalle_pago(request, pk)
    if recurso not in RESOURCES:raise PermissionDenied
    model,titulo=RESOURCES[recurso];empresa=obtener_empresa_usuario(request);objeto=get_object_or_404(model,pk=pk,empresa=empresa)
    if recurso in {"ordenes", "recepciones"} and not request.user.has_perm(
        f"{model._meta.app_label}.view_{model._meta.model_name}"
    ):
        raise PermissionDenied
    if recurso == "ordenes" and objeto.proveedor.empresa_id != empresa.pk:
        raise PermissionDenied
    if recurso == "recepciones" and (objeto.orden.empresa_id != empresa.pk or objeto.orden.proveedor.empresa_id != empresa.pk):
        raise PermissionDenied
    if recurso=="ordenes" and objeto.origen=="INABIE":
        from django.shortcuts import redirect
        return redirect("compras:inabie_orden_detalle",pk=objeto.pk)
    return render(request,"compras/p2p/recurso_detalle.html",{"objeto":objeto,"titulo":titulo,"recurso":recurso,"documentos":obtener_documentos(objeto,empresa)})
