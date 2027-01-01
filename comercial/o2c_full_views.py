import csv
from io import BytesIO
from decimal import Decimal
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse
from django import forms
from django.views.decorators.http import require_http_methods
from compras.models import Proveedor
from django.shortcuts import get_object_or_404,redirect,render
from django.urls import reverse
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.utils import timezone
from django.views.decorators.http import require_POST
from conduces.services import obtener_empresa_usuario
from core.application.operation_context import OperationContext
from comercial.models import *
from comercial.application.o2c_full import *
from comercial.application.o2c_full import _audit
from comercial.application.invoice_finance import (
    historial_financiero_cuenta,
    historial_financiero_factura,
    resumen_factoring,
    resumen_financiero_cuenta,
    resumen_financiero_factura,
)
from comercial.application.factoring_settlement import (
    cerrar_factoring,
    confirmar_condiciones_liquidacion,
    reabrir_factoring,
    revertir_movimiento_factoring,
)
from comercial.financial_forms import (
    FactoringAgreementForm,
    FactoringCloseForm,
    FactoringMovementForm,
    FactoringReopenForm,
    FactoringReverseMovementForm,
    FactoringSettlementTermsForm,
)

def _e(r):
    e=obtener_empresa_usuario(r)
    if not e:raise PermissionDenied
    return e
def _c(r):
    clave = r.headers.get("Idempotency-Key", "")
    if r.method == "POST":
        clave = clave or r.POST.get("clave_idempotencia", "")
    return OperationContext(empresa=_e(r), usuario=r.user, request=r, clave_idempotente=clave)


def _cuenta_detalle(empresa, pk):
    return get_object_or_404(
        CuentaPorCobrar.objects.select_related(
            "factura__cliente", "factura_historica__comprobante", "cliente", "moneda", "moneda__moneda"
        ).prefetch_related(
            "movimientos", "aplicaciones__recibo", "cesion_factoring__movimientos"
        ),
        pk=pk,
        empresa=empresa,
    )


def _factoring_context(request, cuenta, cesion, *, factoring_form=None, movimiento_form=None, liquidacion_form=None, cierre_form=None, reapertura_form=None, reverso_form=None):
    puede = request.user.has_perm("comercial.gestionar_factoring_o2c") and bool(
        cuenta.cliente_id and cuenta.moneda_id
    )
    if puede and not cesion and cuenta.saldo > 0 and factoring_form is None:
        factoring_form = FactoringAgreementForm(
            cuenta=cuenta, initial={"monto_cedido": cuenta.saldo}
        )
    if (
        puede
        and cesion
        and cesion.estado not in {"LIQUIDADA", "CANCELADA", "RECHAZADA"}
        and movimiento_form is None
    ):
        movimiento_form = FactoringMovementForm()
    resumen = resumen_factoring(cesion) if cesion else None
    if puede and cesion and cesion.estado not in {"LIQUIDADA", "CANCELADA", "RECHAZADA"} and liquidacion_form is None:
        vigente = resumen.confirmacion if resumen else None
        liquidacion_form = FactoringSettlementTermsForm(initial={
            "modalidad_comision": getattr(vigente, "modalidad_comision", "MONTO_FIJO"),
            "base_comision": getattr(vigente, "base_comision", cesion.monto_cedido),
            "tasa_comision": getattr(vigente, "tasa_comision", 0),
            "comision_final": getattr(vigente, "comision_final", cesion.comision),
            "otras_deducciones_finales": getattr(vigente, "otras_deducciones_finales", cesion.costo_financiero + cesion.descuentos_adicionales),
            "referencia": getattr(vigente, "referencia", ""),
        })
    puede_cerrar = request.user.has_perm("comercial.cerrar_factoring_o2c")
    if puede_cerrar and resumen and resumen.listo_para_cerrar and cierre_form is None:
        cierre_form = FactoringCloseForm(initial={"version_esperada": cesion.version_operativa})
    puede_reabrir = request.user.has_perm("comercial.reabrir_factoring_o2c")
    if puede_reabrir and cesion and cesion.estado == "LIQUIDADA" and reapertura_form is None:
        reapertura_form = FactoringReopenForm(initial={
            "cierre_id": getattr(resumen.cierre_vigente, "pk", None) if resumen else None,
        })
    return {
        "puede_factoring": puede,
        "puede_cerrar_factoring": puede_cerrar,
        "puede_reabrir_factoring": puede_reabrir,
        "puede_revertir_factoring": request.user.has_perm("comercial.revertir_movimiento_factoring"),
        "factoring_form": factoring_form,
        "movimiento_factoring_form": movimiento_form,
        "liquidacion_factoring_form": liquidacion_form,
        "cierre_factoring_form": cierre_form,
        "reapertura_factoring_form": reapertura_form,
        "reverso_factoring_form": reverso_form or FactoringReverseMovementForm(),
        "resumen_factoring": resumen,
    }


def _ver_umpi(request, cuenta):
    return bool(
        cuenta and cuenta.empresa.modulo_compras
        and request.user.has_perms(("comercial.view_cuentaporcobrar", "contabilidad.view_compensacionp2p"))
    )


def _lotes_visibles(request, cuenta):
    if not _ver_umpi(request, cuenta):
        return ()
    return cuenta.aplicaciones_umpi.filter(
        empresa=cuenta.empresa, proveedor__empresa=cuenta.empresa, moneda_id=cuenta.moneda_id,
    ).select_related("proveedor").order_by("-pk")


def _contexto_cxc(request, cuenta, *, factoring_form=None, movimiento_form=None, liquidacion_form=None, cierre_form=None, reapertura_form=None, reverso_form=None):
    historial, cesion = historial_financiero_cuenta(cuenta)
    contexto = {
        "empresa": cuenta.empresa,
        "cuenta": cuenta,
        "documento": cuenta.documento,
        "resumen": resumen_financiero_cuenta(cuenta),
        "cesion": cesion,
        "historial_financiero": historial,
        "movimientos": cuenta.movimientos.order_by("-fecha"),
        "aplicaciones": cuenta.aplicaciones.filter(revertida=False)
        .select_related("recibo")
        .order_by("-fecha"),
        "aplicaciones_umpi": _lotes_visibles(request, cuenta),
        "puede_umpi": _ver_umpi(request, cuenta) and request.user.has_perm("contabilidad.aplicar_compensacion_p2p"),
        "puede_cobrar": request.user.has_perm("comercial.registrar_cobro")
        and bool(cuenta.cliente_id and cuenta.moneda_id),
        "factoring_action": reverse("comercial:cxc_factoring", args=[cuenta.pk]),
        "movimiento_factoring_action": reverse(
            "comercial:cxc_factoring_movimiento", args=[cuenta.pk]
        ),
    }
    contexto.update(
        _factoring_context(
            request,
            cuenta,
            cesion,
            factoring_form=factoring_form,
            movimiento_form=movimiento_form,
            liquidacion_form=liquidacion_form,
            cierre_form=cierre_form,
            reapertura_form=reapertura_form,
            reverso_form=reverso_form,
        )
    )
    return contexto


def _contexto_factura(request, factura, resumen, historial, cesion, *, factoring_form=None, movimiento_form=None, liquidacion_form=None, cierre_form=None, reapertura_form=None, reverso_form=None):
    cuenta = factura.cuenta_cobrar
    contexto = {
        "empresa": factura.empresa,
        "factura": factura,
        "cuenta": cuenta,
        "documento": factura,
        "resumen": resumen,
        "historial_financiero": historial,
        "cesion": cesion,
        "puede_cobrar": request.user.has_perm("comercial.registrar_cobro"),
        "puede_nc": request.user.has_perm("comercial.add_notacreditoventa"),
        "puede_nd": request.user.has_perm("comercial.add_notadebitoventa"),
        "aplicaciones_umpi": _lotes_visibles(request, cuenta),
        "puede_umpi": _ver_umpi(request, cuenta) and request.user.has_perm("contabilidad.aplicar_compensacion_p2p"),
        "factoring_action": reverse("comercial:factura_factoring", args=[factura.pk]),
        "movimiento_factoring_action": reverse(
            "comercial:factura_factoring_movimiento", args=[factura.pk]
        ),
    }
    contexto.update(
        _factoring_context(
            request,
            cuenta,
            cesion,
            factoring_form=factoring_form,
            movimiento_form=movimiento_form,
            liquidacion_form=liquidacion_form,
            cierre_form=cierre_form,
            reapertura_form=reapertura_form,
            reverso_form=reverso_form,
        )
    )
    return contexto
class EntidadFactorForm(forms.ModelForm):
    class Meta:
        model = EntidadFactoring
        fields = ("nombre", "identificacion", "contacto", "proveedor", "activa")
        labels = {"identificacion": "RNC / identificación", "proveedor": "También proveedor de compras"}

    def __init__(self, *args, empresa, usuario, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.empresa = empresa
        if empresa.modulo_compras and usuario.has_perm("compras.view_proveedor"):
            self.fields["proveedor"].queryset = Proveedor.objects.filter(empresa=empresa)
        else:
            del self.fields["proveedor"]

    def clean(self):
        data = super().clean()
        if "proveedor" not in self.fields and self.data.get("proveedor"):
            raise forms.ValidationError("No puede vincular proveedores.")
        otras = EntidadFactoring.objects.filter(empresa=self.instance.empresa).exclude(pk=self.instance.pk)
        if data.get("nombre") and otras.filter(nombre__iexact=data["nombre"]).exists():
            self.add_error("nombre", "Esta entidad ya está registrada.")
        if data.get("proveedor") and otras.filter(proveedor=data["proveedor"]).exists():
            self.add_error("proveedor", "Ese proveedor ya tiene un rol de factoring.")
        return data


@login_required
@require_http_methods(["GET", "POST"])
def entidades_factor(request, pk=None):
    from django.db import IntegrityError, transaction

    empresa = _e(request)
    if not empresa.modulo_facturacion or not empresa.activa or not request.user.has_perm("comercial.gestionar_factoring_o2c"):
        raise PermissionDenied
    entidades = EntidadFactoring.objects.filter(empresa=empresa)
    item = get_object_or_404(entidades, pk=pk) if pk else None
    form = EntidadFactorForm(
        request.POST if request.method == "POST" else None,
        instance=item, empresa=empresa, usuario=request.user,
    )
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                entidad = form.save(commit=False)
                if not item:
                    entidad.creado_por = request.user
                entidad.save()
                _audit(_c(request), entidad, "Configuración de entidad de factoring.", a={"activa": entidad.activa})
        except IntegrityError:
            form.add_error(None, "Conflicto al guardar. Revise si ya existe la entidad o el vínculo.")
        else:
            return redirect("comercial:entidades_factor")
    return render(request, "comercial/o2c_full/entidades.html", {
        "empresa": empresa, "form": form, "entidades": entidades,
        "sin_vinculo": CesionFactoring.objects.filter(empresa=empresa, entidad_factor=None),
    }, status=400 if form.is_bound else 200)


@login_required
def dashboard(request):
    e=_e(request);modelos=[ReservaComercial,PreparacionPedido,TareaPicking,PackingPedido,DespachoComercial,ConduceComercial,EntregaComercial,FacturaVenta,CuentaPorCobrar,ReciboCobro,CesionFactoring];kpis={m.__name__:m.objects.filter(empresa=e).count() for m in modelos if hasattr(m,"empresa")};return render(request,"comercial/o2c_full/dashboard.html",{"empresa":e,"kpis":kpis,"facturas":FacturaVenta.objects.filter(empresa=e).select_related("cliente")[:8],"cxc":CuentaPorCobrar.objects.filter(empresa=e).select_related("cliente","factura")[:8]})
@login_required
def listado(request,tipo):
    e=_e(request);mapa={"reservas":ReservaComercial,"preparaciones":PreparacionPedido,"picking":TareaPicking,"packing":PackingPedido,"despachos":DespachoComercial,"conduces":ConduceComercial,"entregas":EntregaComercial,"facturas":FacturaVenta,"cxc":CuentaPorCobrar,"cobros":ReciboCobro,"factoring":CesionFactoring};m=mapa.get(tipo)
    if not m:raise PermissionDenied
    if tipo == "factoring" and not request.user.has_perm("comercial.view_cesionfactoring"):
        raise PermissionDenied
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
            resumen = resumen_financiero_cuenta(cuenta)
            filas.append({
                "cuenta": cuenta,
                "resumen": resumen,
                "original": resumen.importe_original,
                "creditos": resumen.notas_credito,
                "debitos": resumen.notas_debito,
                "ajustado": resumen.importe_ajustado,
                "cobros": resumen.cobros_aplicados,
                "compensaciones": resumen.compensaciones_aplicadas,
                "otros_ajustes": resumen.otros_ajustes,
            })
        return render(request,"comercial/o2c_full/cxc_lista.html",{"empresa":e,"pagina":pagina,"filas":filas,"filtros":request.GET})
    return render(request,"comercial/o2c_full/lista.html",{"empresa":e,"titulo":tipo.title(),"tipo":tipo,"items":m.objects.filter(empresa=e).order_by("-pk")[:100]})
@login_required
def factura_financiera(request,pk):
    e=_e(request)
    if not request.user.has_perm("comercial.view_facturaventa"):raise PermissionDenied
    factura,resumen=resumen_financiero_factura(empresa=e,factura_id=pk)
    historial,cesion=historial_financiero_factura(factura)
    return render(
        request,
        "comercial/o2c_full/factura_financiera.html",
        _contexto_factura(request, factura, resumen, historial, cesion),
    )
@login_required
def cxc_detalle(request,pk):
    e=_e(request)
    if not request.user.has_perm("comercial.view_cuentaporcobrar"):raise PermissionDenied
    cuenta=_cuenta_detalle(e,pk)
    return render(
        request,
        "comercial/o2c_full/cxc_detalle.html",
        _contexto_cxc(request, cuenta),
    )
@require_POST
@login_required
def cxc_factoring(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.gestionar_factoring_o2c"):raise PermissionDenied
    cuenta=_cuenta_detalle(c.empresa,pk)
    if not cuenta.cliente_id or not cuenta.moneda_id:raise PermissionDenied
    form=FactoringAgreementForm(request.POST,cuenta=cuenta)
    if form.is_valid():
        try:
            solicitar_factoring(context=c,cuenta_id=cuenta.pk,**form.service_data())
        except ValidationError as exc:
            form.add_error(None,exc)
        else:
            return redirect("comercial:cxc_detalle",pk=cuenta.pk)
    return render(
        request,
        "comercial/o2c_full/cxc_detalle.html",
        _contexto_cxc(request,cuenta,factoring_form=form),
        status=400,
    )


@require_POST
@login_required
def cxc_factoring_movimiento(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.gestionar_factoring_o2c"):raise PermissionDenied
    cuenta=_cuenta_detalle(c.empresa,pk)
    cesion=get_object_or_404(CesionFactoring,empresa=c.empresa,cuenta=cuenta)
    form=FactoringMovementForm(request.POST)
    if form.is_valid():
        try:
            registrar_movimiento_factoring(
                context=c,
                cesion_id=cesion.pk,
                tipo=form.cleaned_data["tipo"],
                monto=form.cleaned_data["monto"],
                referencia=form.cleaned_data["referencia"],
                fecha_efectiva=form.cleaned_data["fecha_efectiva"],
                observaciones=form.cleaned_data["observaciones"],
                medio=form.cleaned_data["medio"],
                monto_anticipo=form.cleaned_data["monto_anticipo"],
                monto_remanente=form.cleaned_data["monto_remanente"],
                monto_reserva=form.cleaned_data["monto_reserva"],
                monto_no_aplicado=form.cleaned_data["monto_no_aplicado"],
                tasa_cambio=form.cleaned_data["tasa_cambio"],
            )
        except ValidationError as exc:
            form.add_error(None,exc)
        else:
            return redirect("comercial:cxc_detalle",pk=cuenta.pk)
    return render(
        request,
        "comercial/o2c_full/cxc_detalle.html",
        _contexto_cxc(request,cuenta,movimiento_form=form),
        status=400,
    )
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
    form=FactoringAgreementForm(request.POST,cuenta=cuenta)
    if form.is_valid():
        try:
            solicitar_factoring(context=c,cuenta_id=cuenta.pk,**form.service_data())
        except ValidationError as exc:
            form.add_error(None,exc)
        else:
            return redirect("comercial:factura_financiera",pk=pk)
    factura,resumen=resumen_financiero_factura(empresa=c.empresa,factura_id=pk)
    historial,cesion=historial_financiero_factura(factura)
    return render(
        request,
        "comercial/o2c_full/factura_financiera.html",
        _contexto_factura(request,factura,resumen,historial,cesion,factoring_form=form),
        status=400,
    )
@require_POST
@login_required
def factura_factoring_movimiento(request,pk):
    c=_c(request)
    if not request.user.has_perm("comercial.gestionar_factoring_o2c"):raise PermissionDenied
    cesion=get_object_or_404(CesionFactoring,empresa=c.empresa,cuenta__factura_id=pk)
    form=FactoringMovementForm(request.POST)
    if form.is_valid():
        try:
            registrar_movimiento_factoring(
                context=c,
                cesion_id=cesion.pk,
                tipo=form.cleaned_data["tipo"],
                monto=form.cleaned_data["monto"],
                referencia=form.cleaned_data["referencia"],
                fecha_efectiva=form.cleaned_data["fecha_efectiva"],
                observaciones=form.cleaned_data["observaciones"],
                medio=form.cleaned_data["medio"],
                monto_anticipo=form.cleaned_data["monto_anticipo"],
                monto_remanente=form.cleaned_data["monto_remanente"],
                monto_reserva=form.cleaned_data["monto_reserva"],
                monto_no_aplicado=form.cleaned_data["monto_no_aplicado"],
                tasa_cambio=form.cleaned_data["tasa_cambio"],
            )
        except ValidationError as exc:
            form.add_error(None,exc)
        else:
            return redirect("comercial:factura_financiera",pk=pk)
    factura,resumen=resumen_financiero_factura(empresa=c.empresa,factura_id=pk)
    historial,_=historial_financiero_factura(factura)
    return render(
        request,
        "comercial/o2c_full/factura_financiera.html",
        _contexto_factura(request,factura,resumen,historial,cesion,movimiento_form=form),
        status=400,
    )


def _factoring_cuenta_y_cesion(context, pk):
    cesion = get_object_or_404(CesionFactoring, pk=pk, empresa=context.empresa)
    return _cuenta_detalle(context.empresa, cesion.cuenta_id), cesion


@require_POST
@login_required
def factoring_confirmar_liquidacion(request, pk):
    c = _c(request)
    if not request.user.has_perm("comercial.gestionar_factoring_o2c"):
        raise PermissionDenied
    cuenta, cesion = _factoring_cuenta_y_cesion(c, pk)
    form = FactoringSettlementTermsForm(request.POST)
    if form.is_valid():
        try:
            confirmar_condiciones_liquidacion(
                context=c,
                cesion_id=cesion.pk,
                modalidad_comision=form.cleaned_data["modalidad_comision"],
                base_comision=form.cleaned_data["base_comision"],
                tasa_comision=form.cleaned_data["tasa_comision"],
                comision_final=form.cleaned_data["comision_final"],
                otras_deducciones_finales=form.cleaned_data["otras_deducciones_finales"],
                referencia=form.cleaned_data["referencia"],
                fecha_efectiva=form.cleaned_data["fecha_efectiva"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("comercial:cxc_detalle", pk=cuenta.pk)
    return render(
        request,
        "comercial/o2c_full/cxc_detalle.html",
        _contexto_cxc(request, cuenta, liquidacion_form=form),
        status=400,
    )


@require_POST
@login_required
def factoring_cerrar(request, pk):
    c = _c(request)
    if not request.user.has_perm("comercial.cerrar_factoring_o2c"):
        raise PermissionDenied
    cuenta, cesion = _factoring_cuenta_y_cesion(c, pk)
    form = FactoringCloseForm(request.POST)
    if form.is_valid():
        try:
            cerrar_factoring(
                context=c,
                cesion_id=cesion.pk,
                version_esperada=form.cleaned_data["version_esperada"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("comercial:cxc_detalle", pk=cuenta.pk)
    return render(
        request,
        "comercial/o2c_full/cxc_detalle.html",
        _contexto_cxc(request, cuenta, cierre_form=form),
        status=400,
    )


@require_POST
@login_required
def factoring_reabrir(request, pk):
    c = _c(request)
    if not request.user.has_perm("comercial.reabrir_factoring_o2c"):
        raise PermissionDenied
    cuenta, cesion = _factoring_cuenta_y_cesion(c, pk)
    form = FactoringReopenForm(request.POST)
    if form.is_valid():
        try:
            reabrir_factoring(
                context=c,
                cesion_id=cesion.pk,
                cierre_id=form.cleaned_data.get("cierre_id"),
                motivo=form.cleaned_data["motivo"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("comercial:cxc_detalle", pk=cuenta.pk)
    return render(
        request,
        "comercial/o2c_full/cxc_detalle.html",
        _contexto_cxc(request, cuenta, reapertura_form=form),
        status=400,
    )


@require_POST
@login_required
def factoring_revertir_movimiento(request, pk):
    c = _c(request)
    if not request.user.has_perm("comercial.revertir_movimiento_factoring"):
        raise PermissionDenied
    cuenta, cesion = _factoring_cuenta_y_cesion(c, pk)
    form = FactoringReverseMovementForm(request.POST)
    if form.is_valid():
        try:
            revertir_movimiento_factoring(
                context=c,
                cesion_id=cesion.pk,
                movimiento_id=form.cleaned_data["movimiento_id"],
                motivo=form.cleaned_data["motivo"],
            )
        except (ValidationError, MovimientoFactoring.DoesNotExist) as exc:
            form.add_error(None, exc)
        else:
            return redirect("comercial:cxc_detalle", pk=cuenta.pk)
    return render(
        request,
        "comercial/o2c_full/cxc_detalle.html",
        _contexto_cxc(request, cuenta, reverso_form=form),
        status=400,
    )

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
    if tipo == "cxc" and not request.user.has_perm("comercial.exportar_cxc"):
        raise PermissionDenied
    rows=[[x.pk,getattr(x,"numero",x.pk),getattr(x,"estado","")] for x in mapa[tipo].objects.filter(empresa=e)]
    if formato=="csv":
        r=HttpResponse(content_type="text/csv");w=csv.writer(r);w.writerow(["ID","Número","Estado"]);[w.writerow(row) for row in rows];return r
    if formato=="xlsx":
        from openpyxl import Workbook
        wb=Workbook();ws=wb.active;ws.append(["ID","Número","Estado"]);[ws.append(row) for row in rows];b=BytesIO();wb.save(b);return HttpResponse(b.getvalue(),content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return render(request,"comercial/o2c_full/impresion.html",{"empresa":e,"titulo":tipo,"rows":rows})
