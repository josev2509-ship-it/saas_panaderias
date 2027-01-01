"""Entradas privadas. No cambia los permisos de la administración ni del motor contable."""
import hashlib
from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from rrhh.access import gestion_humana_requerida
from rrhh.models import ContratoEmpleado, ReingresoEmpleado
from tesoreria.models import CuentaBancariaEmpresa

from . import capital, episodios, fiscal, reversion_integral
from .models import CobroCapital, Nomina, PrestamoEmpleado, ObligacionPagoNomina
from .views import _operation_context


class Deposito(forms.Form):
    cuenta = forms.ModelChoiceField(queryset=CuentaBancariaEmpresa.objects.none(), label="Banco receptor · DOP")
    monto = forms.DecimalField(max_digits=18, decimal_places=2, min_value=0, label="Capital recibido")
    fecha = forms.DateField(widget=forms.DateInput(format="%Y-%m-%d",attrs={"type":"date"}))
    referencia = forms.CharField(max_length=80, label="Referencia única del ingreso")
    clave = forms.UUIDField(widget=forms.HiddenInput)


class Motivo(forms.Form):
    motivo = forms.CharField(min_length=5,max_length=200,label="Motivo y soporte del retorno")


class Revision(forms.Form):
    motivo = forms.CharField(min_length=5,max_length=200,label="Motivo de rectificación")
    soporte = forms.CharField(min_length=5,max_length=96,label="Acta de revisión")


class Laboral(forms.Form):
    contrato=forms.ModelChoiceField(queryset=ContratoEmpleado.objects.none(),label="Nuevo contrato firmado")
    soporte=forms.CharField(max_length=96,min_length=5,label="Referencia del expediente")
    continuidad=forms.ChoiceField(choices=(("","Seleccione"),("PENDIENTE","Sin dictamen · no calcular antigüedad"),
        ("CONTINUA","Continuidad documentada"),("SEPARADA","Relaciones separadas por dictamen")))


class Expediente(forms.Form):
    hecho=forms.DateField(widget=forms.DateInput(attrs={"type":"date"}),label="Fecha acreditada de disponibilidad")
    soporte=forms.CharField(max_length=96,min_length=5,label="Acta y conciliación del mes")
    referencia=forms.CharField(max_length=96,min_length=5,label="Folio de aprobación")
    registro=forms.DateField(widget=forms.DateInput(attrs={"type":"date"}),label="Fecha de registro contable")
    eventual=forms.ChoiceField(label="Tratamiento",choices=(("","Seleccione"),("DISPONIBLE","Primera disponibilidad"),
        ("PREVIO","Retención ya declarada"),("OMISION","Anotar incidencia y bloquear pago"),
        ("RECTIFICACION","Rectificación documentada")))
    clasificacion=forms.ChoiceField(label="Naturaleza acreditada",choices=(("","Seleccione"),
        ("ORDINARIO_UNICO","Salario ordinario único"),
        ("MEJORA_NAVIDAD_NO_ORDINARIA","Mejora no ordinaria, distinta de utilidades")))
    base_mes=forms.DecimalField(label="Otra base imponible del mes, sin esta partida",decimal_places=2,max_digits=16,min_value=0)
    retenido_mes=forms.DecimalField(label="ISR aplicado sobre esa otra base",decimal_places=2,max_digits=16,min_value=0)
    declaracion=forms.CharField(required=False,max_length=96,label="Declaración original o rectificativa")


def _datos(request):
    return request.POST if request.method=="POST" else None


def _pantalla(req, titulo, alcance, destino, *, form=None, rows=None, activo=True, **extra):
    return render(req,"nomina/operacion_privada.html", dict(
        titulo=titulo,alcance=alcance,volver=destino,form=form,registros=rows,habilitado=activo,**extra))


def _ok(form, servicio, params):
    if not form.is_valid():
        return False
    try:
        servicio(**params,**form.cleaned_data)
        return True
    except ValidationError as exc:
        form.add_error(None," · ".join(exc.messages))
        return False


@login_required
@require_http_methods(["GET","POST"])
@gestion_humana_requerida("nomina.view_prestamoempleado")
@permission_required(("nomina.view_prestamoempleado","nomina.view_cobrocapital"),raise_exception=True)
def capital_banco(request, pk):
    ctx=_operation_context(request)
    item=get_object_or_404(PrestamoEmpleado,empresa=ctx.empresa,empleado__empresa=ctx.empresa,pk=pk,tipo="PRESTAMO")
    data=_datos(request)
    permitted=request.user.has_perms(("nomina.add_cobrocapital","tesoreria.add_movimientotesoreria",
                                      "contabilidad.contabilizar_asiento"))
    if data is not None and not permitted:

        raise PermissionDenied
    form=Deposito(data,initial={"clave":uuid4(),"fecha":timezone.localdate()})
    form.fields["cuenta"].queryset=CuentaBancariaEmpresa.objects.filter(
        empresa=ctx.empresa,activa=True,moneda__empresa=ctx.empresa,moneda__activa=True,moneda__es_base=True)
    if data is not None and _ok(form,capital.cobrar,dict(context=ctx,prestamo=item)):
        return redirect("nomina:capital_banco",pk=item.pk)
    rows=item.abonos_banco.filter(empresa=ctx.empresa,cuenta__empresa=ctx.empresa).order_by("-fecha","-pk")
    return _pantalla(request,"Cobro de préstamo","Identifique un ingreso ya recibido. Se aplica al capital pendiente, en orden de cuota. No es salario.",
        "nomina:prestamo_detalle",obj=item,form=form,activo=permitted and (item.estado=="ACTIVO" or form.is_bound),
        rows=rows,capital=True,retorna=request.user.has_perms(("nomina.change_cobrocapital",
        "tesoreria.add_movimientotesoreria","contabilidad.contabilizar_asiento")),accion="Registrar ingreso")


@login_required
@require_http_methods(["GET","POST"])
@gestion_humana_requerida("nomina.view_prestamoempleado")
@permission_required(("nomina.view_prestamoempleado","nomina.view_cobrocapital"),raise_exception=True)
def recibo_capital(request,pk):
    ctx=_operation_context(request)
    r=get_object_or_404(CobroCapital,pk=pk,empresa=ctx.empresa,prestamo__empresa=ctx.empresa,
        prestamo__empleado__empresa=ctx.empresa,movimiento__empresa=ctx.empresa,
        asiento__empresa=ctx.empresa,cuenta__empresa=ctx.empresa)
    if request.method=="POST":
        form=Motivo(request.POST)
        if not request.user.has_perm("nomina.change_cobrocapital"):

            raise PermissionDenied
        if _ok(form,capital.deshacer_cobro,dict(context=ctx,cobro=r)):
            return redirect("nomina:capital_banco",pk=r.prestamo_id)
        return _pantalla(request,"Retorno de capital","Solo con salida documentada.",
            "nomina:capital_banco",obj=r.prestamo,form=form,accion="Registrar retorno")
    blob=bytes(r.recibo)
    if not blob or hashlib.sha256(blob).hexdigest()!=r.sha256:
        raise Http404
    response=HttpResponse(blob,content_type="application/pdf")
    response["Content-Disposition"]=f'inline; filename="capital-{r.pk}.pdf"'
    response["Cache-Control"]="private, no-store"
    return response


@login_required
@require_http_methods(["GET","POST"])
@gestion_humana_requerida("nomina.change_nomina")
@permission_required(("nomina.add_reversiondevengo","nomina.change_nomina","nomina.revertir_pago_nomina",
                      "contabilidad.contabilizar_asiento"),raise_exception=True)
def expediente(request,pk):
    ctx=_operation_context(request)
    item=get_object_or_404(Nomina,empresa=ctx.empresa,pk=pk,periodo__empresa=ctx.empresa)
    form=Revision(_datos(request))
    for o in ObligacionPagoNomina.objects.filter(empresa=ctx.empresa,empleado__empresa=ctx.empresa,
            detalle_nomina__nomina=item).order_by("pk"):
        for clase,rows in (("pago",o.pagos.filter(estado="EFECTIVO")),("remesa",o.remesas.filter(retorno=None))):
            for r in rows.filter(empresa=ctx.empresa):
                form.fields[f"{clase}:{r.pk}"]=forms.CharField(max_length=80,min_length=5,
                    label=f"Folio de retorno de {clase} #{r.pk} · {r.monto:,.2f}")
    def ejecutar(motivo,soporte,**refs):
        reversion_integral.revertir_devengo(context=ctx,nomina=item,motivo=motivo,soporte=soporte,retornos=refs)
    if request.method=="POST" and _ok(form,ejecutar,{}):
        return redirect("nomina:expediente",pk=item.pk)
    return _pantalla(request,"Reversión de devengo","El asiento no recupera fondos. Verifique cada devolución real antes de confirmar.",
            "nomina:detalle",obj=item,form=form,activo=item.estado in ("CERRADA","APROBADA"),
            accion="Confirmar compensación",rev=item,registro=item.anulacion_devengo if hasattr(item,"anulacion_devengo") else None)


@login_required
@require_http_methods(["GET","POST"])
@gestion_humana_requerida("nomina.change_nomina")
@permission_required(("nomina.add_politicareingreso","nomina.change_nomina","rrhh.change_empleado"),raise_exception=True)
def episodio(request,pk):
    ctx=_operation_context(request)
    ep=get_object_or_404(ReingresoEmpleado,pk=pk,empresa=ctx.empresa,empleado__empresa=ctx.empresa)
    form=Laboral(_datos(request))
    form.fields["contrato"].queryset=ContratoEmpleado.objects.filter(empresa=ctx.empresa,
        empleado=ep.empleado,firmado=True,inicio=ep.fecha_reingreso,estado="ACTIVO")
    if request.method=="POST" and _ok(form,episodios.habilitar_reingreso,dict(context=ctx,episodio=ep)):
        return redirect("nomina:episodio",pk=ep.pk)
    return _pantalla(request,"Validación del reingreso","La continuidad requiere dictamen. Este vínculo no reabre liquidaciones anteriores.",
        "nomina:episodio",obj=ep,form=form,activo=not hasattr(ep,"control_nomina"),trabajo=ep,accion="Registrar vínculo")


@login_required
@require_http_methods(["GET","POST"])
@gestion_humana_requerida("nomina.view_obligacionpagonomina")
@permission_required(("nomina.view_obligacionpagonomina","nomina.view_evidenciafiscalnomina"),raise_exception=True)
def sustento(request,pk):
    ctx=_operation_context(request)
    src=get_object_or_404(ObligacionPagoNomina,pk=pk,empresa=ctx.empresa,empleado__empresa=ctx.empresa)
    if src.detalle_nomina_id:
        if src.detalle_nomina.nomina.empresa_id!=ctx.empresa.pk or src.detalle_nomina.empleado_id!=src.empleado_id:
            raise Http404
    elif src.regalia.empresa_id!=ctx.empresa.pk or src.regalia.empleado_id!=src.empleado_id:
        raise Http404
    data=_datos(request)
    rows=src.constancias_fiscales.filter(empresa=ctx.empresa,empleado=src.empleado).order_by("pk")
    permitted=request.user.has_perms(("nomina.add_evidenciafiscalnomina","nomina.reconocer_obligacion_pago",
                                      "contabilidad.contabilizar_asiento"))
    form=Expediente(data)
    if src.regalia_id:
        form.fields["eventual"].choices=[("DISPONIBLE","Primera disponibilidad")]
        form.fields["clasificacion"].choices=[("MEJORA_NAVIDAD_NO_ORDINARIA","Mejora de Navidad sin participación en utilidades")]
    def registrar(**d):
        if d["eventual"]=="OMISION":
            fiscal.omision(context=ctx,obligacion=src,hecho=d["hecho"],referencia=d["referencia"],declaracion=d["declaracion"])
        else:
            previo=rows.filter(clase="OMISION").first() if d["eventual"]=="RECTIFICACION" else None
            fiscal.sustentar(context=ctx,obligacion=src,original=previo,**d)
    if data is not None:
        if not permitted:

            raise PermissionDenied
        if _ok(form,registrar,{}):
            return redirect("nomina:sustento",pk=pk)
    return _pantalla(request,"Retenciones documentadas","El mes se determina por el pago o crédito en cuenta sustentado, no por el nombre de la nómina. Sin envío fiscal.",
        "nomina:sustento",obj=src,origen=src,form=form,activo=permitted and (
        form.is_bound or not rows.exclude(clase="OMISION").exists()),rows=rows,accion="Validar soporte y registrar")
