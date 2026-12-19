import csv
from io import BytesIO
from decimal import Decimal
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404,redirect,render
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.utils import timezone
from django.views.decorators.http import require_POST
from conduces.services import obtener_empresa_usuario
from core.application.operation_context import OperationContext
from comercial.models import *
from comercial.application.o2c_full import *
from comercial.application.invoice_finance import historial_financiero_factura, resumen_financiero_factura

def _e(r):
    e=obtener_empresa_usuario(r)
    if not e:raise PermissionDenied
    return e
def _c(r):return OperationContext(empresa=_e(r),usuario=r.user,request=r,clave_idempotente=r.headers.get("Idempotency-Key",""))
@login_required
def dashboard(request):
    e=_e(request);modelos=[ReservaComercial,PreparacionPedido,TareaPicking,PackingPedido,DespachoComercial,ConduceComercial,EntregaComercial,FacturaVenta,CuentaPorCobrar,ReciboCobro,CesionFactoring];kpis={m.__name__:m.objects.filter(empresa=e).count() for m in modelos if hasattr(m,"empresa")};return render(request,"comercial/o2c_full/dashboard.html",{"empresa":e,"kpis":kpis,"facturas":FacturaVenta.objects.filter(empresa=e).select_related("cliente")[:8],"cxc":CuentaPorCobrar.objects.filter(empresa=e).select_related("cliente","factura")[:8]})
@login_required
def listado(request,tipo):
    e=_e(request);mapa={"reservas":ReservaComercial,"preparaciones":PreparacionPedido,"picking":TareaPicking,"packing":PackingPedido,"despachos":DespachoComercial,"conduces":ConduceComercial,"entregas":EntregaComercial,"facturas":FacturaVenta,"cxc":CuentaPorCobrar,"cobros":ReciboCobro,"factoring":CesionFactoring};m=mapa.get(tipo)
    if not m:raise PermissionDenied
    if tipo=="cxc":
        if not request.user.has_perm("comercial.view_cuentaporcobrar"):raise PermissionDenied
        q=CuentaPorCobrar.objects.filter(empresa=e).select_related("factura__cliente","factura_historica__comprobante","cliente").order_by("-fecha_emision","-pk")
        texto=request.GET.get("q","").strip();estado=request.GET.get("estado","");desde=request.GET.get("desde","");hasta=request.GET.get("hasta","");saldo=request.GET.get("saldo","")
        if texto:q=q.filter(Q(factura__numero__icontains=texto)|Q(factura__ncf__icontains=texto)|Q(factura_historica__comprobante__ncf__icontains=texto)|Q(cliente__nombre_comercial__icontains=texto)|Q(cliente_nombre__icontains=texto))
        if estado:q=q.filter(estado=estado)
        if desde:q=q.filter(fecha_emision__gte=desde)
        if hasta:q=q.filter(fecha_emision__lte=hasta)
        if saldo=="pendiente":q=q.filter(saldo__gt=0)
        elif saldo=="cero":q=q.filter(saldo=0)
        pagina=Paginator(q,25).get_page(request.GET.get("page"))
        filas=[]
        for cuenta in pagina:
            creditos=debitos=Decimal("0")
            if cuenta.factura_id:
                creditos=cuenta.factura.notacreditoventa_set.filter(estado__in=["APROBADA","EMITIDA"]).aggregate(t=Sum("total"))["t"] or Decimal("0")
                debitos=cuenta.factura.notadebitoventa_set.filter(estado__in=["APROBADA","EMITIDA"]).aggregate(t=Sum("total"))["t"] or Decimal("0")
            cobros=cuenta.aplicaciones.filter(revertida=False).aggregate(t=Sum("monto"))["t"] or Decimal("0")
            original=cuenta.factura.total if cuenta.factura_id else cuenta.factura_historica.total
            filas.append({"cuenta":cuenta,"original":original,"creditos":creditos,"debitos":debitos,"ajustado":original+debitos-creditos,"cobros":cobros})
        return render(request,"comercial/o2c_full/cxc_lista.html",{"empresa":e,"pagina":pagina,"filas":filas,"filtros":request.GET})
    return render(request,"comercial/o2c_full/lista.html",{"empresa":e,"titulo":tipo.title(),"tipo":tipo,"items":m.objects.filter(empresa=e).order_by("-pk")[:100]})
@login_required
def factura_financiera(request,pk):
    e=_e(request)
    if not request.user.has_perm("comercial.view_facturaventa"):raise PermissionDenied
    factura,resumen=resumen_financiero_factura(empresa=e,factura_id=pk)
    historial,cesion=historial_financiero_factura(factura)
    return render(request,"comercial/o2c_full/factura_financiera.html",{"empresa":e,"factura":factura,"resumen":resumen,"historial_financiero":historial,"cesion":cesion,"puede_cobrar":request.user.has_perm("comercial.registrar_cobro"),"puede_nc":request.user.has_perm("comercial.add_notacreditoventa"),"puede_nd":request.user.has_perm("comercial.add_notadebitoventa"),"puede_factoring":request.user.has_perm("comercial.gestionar_factoring_o2c")})
@login_required
def cxc_detalle(request,pk):
    e=_e(request)
    if not request.user.has_perm("comercial.view_cuentaporcobrar"):raise PermissionDenied
    cuenta=get_object_or_404(CuentaPorCobrar.objects.select_related("factura","factura_historica__comprobante","cliente","moneda"),pk=pk,empresa=e)
    try:cesion=cuenta.cesion_factoring
    except CesionFactoring.DoesNotExist:cesion=None
    return render(request,"comercial/o2c_full/cxc_detalle.html",{"empresa":e,"cuenta":cuenta,"cesion":cesion,"movimientos":cuenta.movimientos.order_by("-fecha"),"aplicaciones":cuenta.aplicaciones.filter(revertida=False).select_related("recibo").order_by("-fecha"),"puede_cobrar":request.user.has_perm("comercial.registrar_cobro") and bool(cuenta.cliente_id and cuenta.moneda_id),"puede_factoring":request.user.has_perm("comercial.gestionar_factoring_o2c") and bool(cuenta.cliente_id and cuenta.moneda_id)})
@require_POST
@login_required
def cxc_factoring(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.gestionar_factoring_o2c"):raise PermissionDenied
    cuenta=get_object_or_404(CuentaPorCobrar,pk=pk,empresa=c.empresa,cliente__isnull=False,moneda__isnull=False)
    solicitar_factoring(context=c,cuenta_id=cuenta.pk,factor=request.POST["factor"],monto=request.POST.get("monto") or cuenta.saldo,porcentaje=request.POST.get("porcentaje") or 0,referencia_contrato=request.POST.get("referencia_contrato",""))
    return redirect("comercial:cxc_detalle",pk=cuenta.pk)
@require_POST
@login_required
def factura_cobrar(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.registrar_cobro"):raise PermissionDenied
    cuenta=get_object_or_404(CuentaPorCobrar,empresa=c.empresa,factura_id=pk)
    monto=Decimal(request.POST["monto"])
    recibo=registrar_cobro(context=c,cliente=cuenta.cliente,moneda=cuenta.moneda,monto=monto,metodo=request.POST.get("metodo","TRANSFERENCIA"),referencia=request.POST.get("referencia",""))
    aplicar_cobro(context=c,recibo_id=recibo.pk,cuenta_id=cuenta.pk,monto=monto)
    return redirect("comercial:factura_financiera",pk=pk)
@require_POST
@login_required
def factura_factoring(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.gestionar_factoring_o2c"):raise PermissionDenied
    cuenta=get_object_or_404(CuentaPorCobrar,empresa=c.empresa,factura_id=pk)
    solicitar_factoring(context=c,cuenta_id=cuenta.pk,factor=request.POST["factor"],monto=request.POST["monto_cedido"],porcentaje=request.POST.get("porcentaje") or 0,modalidad_anticipo=request.POST.get("modalidad_anticipo","PORCENTAJE"),monto_anticipo=request.POST.get("monto_anticipo") or 0,identificacion_factor=request.POST.get("identificacion_factor",""),contacto_factor=request.POST.get("contacto_factor",""),referencia_contrato=request.POST.get("referencia_contrato",""))
    return redirect("comercial:factura_financiera",pk=pk)
@require_POST
@login_required
def factura_factoring_movimiento(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.gestionar_factoring_o2c"):raise PermissionDenied
    cesion=get_object_or_404(CesionFactoring,empresa=c.empresa,cuenta__factura_id=pk)
    registrar_movimiento_factoring(context=c,cesion_id=cesion.pk,tipo=request.POST["tipo"],monto=request.POST["monto"],referencia=request.POST.get("referencia",""),fecha_efectiva=request.POST.get("fecha_efectiva") or None,observaciones=request.POST.get("observaciones",""))
    return redirect("comercial:factura_financiera",pk=pk)
@require_POST
@login_required
def pedido_reservar(request,pk):
    c=_c(request);r=crear_reserva_desde_pedido(context=c,pedido_id=pk);reservar_inventario(context=c,reserva_id=r.pk);return redirect("comercial:o2c_full_lista",tipo="reservas")
@require_POST
@login_required
def reserva_preparar(request,pk):
    o=crear_preparacion(context=_c(request),reserva_id=pk);return redirect("comercial:o2c_full_lista",tipo="preparaciones")
@require_POST
@login_required
def preparacion_validar(request,pk):
    c=_c(request);iniciar_preparacion(context=c,pk=pk);p=validar_preparacion(context=c,pk=pk);generar_picking(context=c,preparacion_id=p.pk);return redirect("comercial:o2c_full_lista",tipo="picking")
@require_POST
@login_required
def picking_completar(request,pk):
    c=_c(request);p=completar_picking(context=c,pk=pk);crear_packing(context=c,picking_id=p.pk);return redirect("comercial:o2c_full_lista",tipo="packing")
@require_POST
@login_required
def packing_despachar(request,pk):
    c=_c(request);p=sellar_packing(context=c,pk=pk,peso=Decimal(request.POST.get("peso",0)));crear_despacho(context=c,packing_ids=[p.pk]);return redirect("comercial:o2c_full_lista",tipo="despachos")
@require_POST
@login_required
def despacho_conduce(request,pk):
    c=_c(request);autorizar_despacho(context=c,pk=pk);emitir_conduce(context=c,despacho_id=pk);return redirect("comercial:o2c_full_lista",tipo="conduces")
@require_POST
@login_required
def conduce_entregar(request,pk):
    confirmar_entrega(context=_c(request),conduce_id=pk,receptor=request.POST.get("receptor","Receptor"));return redirect("comercial:o2c_full_lista",tipo="entregas")
@require_POST
@login_required
def entrega_facturar(request,pk):
    c=_c(request);f=crear_factura_desde_entrega(context=c,entrega_id=pk,vence_el=timezone.localdate()+timezone.timedelta(days=30),ncf=request.POST.get("ncf",""));emitir_factura(context=c,pk=f.pk);return redirect("comercial:o2c_full_lista",tipo="facturas")
@require_POST
@login_required
def cobrar(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.registrar_cobro"):raise PermissionDenied
    cuenta=get_object_or_404(CuentaPorCobrar,pk=pk,empresa=c.empresa,cliente__isnull=False,moneda__isnull=False);m=Decimal(request.POST["monto"]);r=registrar_cobro(context=c,cliente=cuenta.cliente,moneda=cuenta.moneda,monto=m,metodo=request.POST.get("metodo","TRANSFERENCIA"),referencia=request.POST.get("referencia",""));aplicar_cobro(context=c,recibo_id=r.pk,cuenta_id=cuenta.pk,monto=m);return redirect("comercial:cxc_detalle",pk=cuenta.pk)
@login_required
def exportar(request,tipo,formato):
    e=_e(request);mapa={"facturas":FacturaVenta,"cxc":CuentaPorCobrar,"cobros":ReciboCobro,"entregas":EntregaComercial,"despachos":DespachoComercial}
    if tipo not in mapa:
        from .o2c_views import exportar as exportar_legacy
        return exportar_legacy(request,tipo,formato)
    rows=[[x.pk,getattr(x,"numero",x.pk),getattr(x,"estado","")] for x in mapa[tipo].objects.filter(empresa=e)]
    if formato=="csv":
        r=HttpResponse(content_type="text/csv");w=csv.writer(r);w.writerow(["ID","Número","Estado"]);[w.writerow(row) for row in rows];return r
    if formato=="xlsx":
        from openpyxl import Workbook
        wb=Workbook();ws=wb.active;ws.append(["ID","Número","Estado"]);[ws.append(row) for row in rows];b=BytesIO();wb.save(b);return HttpResponse(b.getvalue(),content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return render(request,"comercial/o2c_full/impresion.html",{"empresa":e,"titulo":tipo,"rows":rows})
