import csv
from uuid import uuid4
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.core.files.base import ContentFile
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_http_methods
from django.utils import timezone

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from conduces.tenant_context import obtener_empresa_requerida
from rrhh.access import gestion_humana_requerida, tiene_autorizacion_gestion_humana as gestion_permitida
from rrhh.models import Empleado, HistorialLaboral, SolicitudDocumentoRRHH
from documentos.models import TipoDocumento
from documentos.services import crear_documento_asociado
from core.application.operation_context import OperationContext

from .cortes import fechas_soporte
from .documents import employee_document_pdf, loan_statement_pdf, payroll_pdf, payroll_xlsx, payslip_pdf, payslips_zip, regalia_pdf, settlement_pdf
from .deduction_services import finalize_payroll_obligations
from .forms import (
    tipos_quincenales,
    AcumuladoInicialRegaliaForm,
    AjusteRegaliaForm,
    AsignacionConceptoForm,
    ConceptoForm,
    LiquidacionForm,
    NovedadForm,
    ParametroLegalManualForm,
    PeriodoForm,
    PlantillaDocumentoForm,
    PrestamoForm,
    RegaliaCalculoForm,
    ConciliacionPagoNominaForm,
    PagoNominaForm,
    ReversionPagoNominaForm,
)
from .informes_privados import historial_informes
from .loan_services import finalize_payroll_loans, loan_totals, prepare_loan
from .labor_settlement import calculate_settlement
from .models import (
    AcumuladoInicialRegalia,
    AsignacionConceptoEmpleado,
    ConceptoNomina,
    ConsultaParametroOficial,
    DetalleNominaEmpleado,
    HistorialNomina,
    LiquidacionLaboral,
    Nomina,
    NovedadNomina,
    ParametroLegalNomina,
    PeriodoNomina,
    TipoNomina,
    PlantillaDocumentoRRHH,
    PrestamoEmpleado,
    RegaliaPascual,
    ObligacionPagoNomina,
    PagoNomina,
    ReciboNomina,
)
from .payment_services import (
    adjust_annual_entitlement,
    archive_approved_payslip,
    check_internal_consistency,
    ensure_payroll_obligation,
    ensure_regalia_obligation,
    generate_payment_document,
    recognize_obligation,
    reconcile_payment,
    register_payment,
    reverse_payment,
    unreconcile_payment,
)
from documentos.models import Documento
from .official_parameters import apply_official_update, search_official_updates
from .parameter_catalog import content_hash, ensure_offline_catalog, normalized_parameter_payload
from .payroll_engine import resumen_ciclo_quincenal
from .regalia_services import calculate_regalia
from .services import procesar_nomina


def _e(request):
    return getattr(request, "empresa_operativa", None) or obtener_empresa_requerida(
        request, permitir_soporte=True
    )


def _audit(request, obj, description, before=None, after=None):
    return registrar_evento(empresa=_e(request), usuario=request.user, request=request, objeto=obj, modulo="nomina", accion=EventoAuditoria.Accion.EDITAR if before else EventoAuditoria.Accion.CREAR, descripcion=description, datos_anteriores=before, datos_nuevos=after)


def _operation_context(request, *, key=""):
    return OperationContext(
        empresa=_e(request), usuario=request.user, request=request,
        clave_idempotente=key, origen="nomina.web",
    )


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def dashboard(request):
    periods = (PeriodoNomina.objects.filter(empresa=_e(request), tipo__empresa=_e(request))
               .select_related("tipo", "nomina").filter(Q(nomina__isnull=True) | Q(nomina__empresa=_e(request)))
               .order_by("-desde", "-pk"))
    payrolls = Nomina.objects.filter(
        empresa = _e(request), periodo__empresa=_e(request), periodo__tipo__empresa=_e(request)
    ).select_related("periodo__tipo").order_by("-periodo__desde", "-pk")
    current = payrolls.first()
    return render(request, "nomina/dashboard.html", {
        "periodos": periods, "nominas": payrolls, "nomina_actual": current,
        "crear_periodo": _perm(request, "add_periodonomina"),
    })


def _perm(request, code):
    return gestion_permitida(request, "nomina." + code)


def _periodo(request, pk, *, lock=False):
    qs = PeriodoNomina.objects.select_related("tipo").filter(empresa=_e(request), tipo__empresa=_e(request))
    if lock:
        qs = qs.select_for_update(of=("self",))
    obj = get_object_or_404(qs, pk=pk)
    if obj.empleados.exclude(empresa_id=obj.empresa_id).exists():
        raise Http404
    return obj


def _corrida(period, *, lock=False):
    qs = Nomina.objects.filter(periodo=period)
    if qs.exclude(empresa_id=period.empresa_id).exists():
        raise Http404
    payroll = (qs.select_for_update() if lock else qs).first()
    if payroll and payroll.detalles.exclude(empleado__empresa_id=period.empresa_id).exists():
        raise Http404
    return payroll


def _bloqueo_edicion(period, payroll):
    if period.estado != "ABIERTO":
        return "El período ya no está abierto. Su calendario es de consulta."
    if period.tipo.periodicidad.upper() != "QUINCENAL":
        return "Este calendario es de otra frecuencia. El editor quincenal no lo modifica."
    if payroll and payroll.estado != "BORRADOR":
        return "El calendario quedó fijado al calcular. No se pueden editar las fechas de esa versión."
    if period.fecha_pago_efectiva:
        return "Existe una fecha histórica de pago; el calendario se conserva."
    return ""


def _edicion(request, period=None):
    company = _e(request)
    if not _perm(request, "view_nomina") or (period and not _perm(request, "view_periodonomina")):
        raise PermissionDenied
    if request.method == "POST":
        # Serializa alta de plantilla y comprobación de solapes de una misma empresa.
        type(company)._default_manager.select_for_update().get(pk=company.pk)
    payroll = None
    if period:
        period = _periodo(request, period, lock=request.method == "POST")
        payroll = _corrida(period, lock=request.method == "POST")
        stop = _bloqueo_edicion(period, payroll)
        if stop:
            return HttpResponse(stop, status=409)
    before = _fechas(period) if period else None
    form = PeriodoForm(request.POST if request.method == "POST" else None, instance=period, empresa=company)
    if request.method == "POST" and form.is_valid():
        # ModelForm aplica los datos al objeto; el GET no abre una corrida ni un tercero.
        if not period or form.has_changed():
            obj = form.save()
            _audit(request, obj, "Calendario de nómina actualizado." if period else "Período de nómina creado.",
                   before = before or None, after=_fechas(obj))
        else:
            obj = period
        messages.success(request, "Período guardado. No se ha realizado ningún pago.")
        return redirect("nomina:periodo", pk=obj.pk)
    return render(request, "nomina/periodo_form.html", {
        "form": form, "periodo": period, "configurable": _perm(request, "add_tiponomina"),
        "sin_tipos": not form.fields["tipo"].queryset.exists(),
    })


def _fechas(o):
    return {k: str(getattr(o, k)) for k in ("tipo_id", "naturaleza", "ciclo", "quincena", "desde",
                                          "hasta", "corte_novedades", "fecha_pago_prevista", "calendario_version")}


@login_required
@require_http_methods(["GET", "POST"])
@gestion_humana_requerida("nomina.add_periodonomina")
@transaction.atomic
def periodo_crear(request):
    return _edicion(request)


@login_required
@require_http_methods(["GET", "POST"])
@gestion_humana_requerida("nomina.change_periodonomina")
@transaction.atomic
def periodo_editar(request, pk):
    return _edicion(request, pk)


@login_required
@require_POST
@gestion_humana_requerida("nomina.add_tiponomina")
@transaction.atomic
def configurar_quincenal(request):
    if not _perm(request, "add_periodonomina") or not _perm(request, "view_nomina"):
        raise PermissionDenied
    if set(request.POST) - {"csrfmiddlewaretoken"}:
        return HttpResponse("La plantilla y la empresa se determinan en el servidor.", status=400)
    company = _e(request)
    type(company)._default_manager.select_for_update().get(pk=company.pk)
    qs = tipos_quincenales(company)
    if not qs.exists():
        kind = TipoNomina.objects.create(empresa=company, nombre="Salario mensual", periodicidad="QUINCENAL")
        _audit(request, kind, "Configuración de nómina quincenal creada.", after={"periodicidad": "QUINCENAL"})
    return redirect("nomina:periodo_crear")


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def periodo(request, pk):
    period = _periodo(request, pk)
    payroll = _corrida(period)
    locked = _bloqueo_edicion(period, payroll)
    allowed = _acciones(request, period, payroll)
    return render(request, "nomina/periodo.html", {
        "periodo": period, "corrida": payroll, "acciones": allowed, "bloqueo": locked,
        "editable": not locked and _perm(request, "change_periodonomina") and _perm(request, "view_periodonomina"),
        "historica": period.fecha_pago_efectiva, "estado": period.estado,
    })


def _acciones(request, per, payroll):
    actions = []
    status = payroll.estado if payroll else None
    if payroll and payroll.estado == "APROBADA" and per.estado in {"ABIERTO", "CERRADO"}:
        if _perm(request, "change_nomina"):
            actions.append(("cerrar", "Cerrar nómina"))
        return actions
    if per.estado != "ABIERTO" or per.fecha_pago_efectiva:
        return actions
    if status in (None, "BORRADOR", "CALCULADA") and _perm(request, "add_nomina"):
        if not payroll:
            actions.append(("borrador", "Guardar borrador"))
        actions.append(("calcular", "Recalcular" if status == "CALCULADA" else "Calcular nómina"))
    if _perm(request, "change_nomina"):
        if (status == "CALCULADA" and not payroll.requiere_revision
                and not payroll.incidencias_calculo.filter(bloqueante=True).exists()
                and payroll.detalles.filter(empleado__empresa=per.empresa).exists()):
            actions.append(("aprobar", "Aprobar nómina"))
    return actions


@login_required
@gestion_humana_requerida("nomina.view_nomina")
@transaction.atomic
def accion_periodo(request, pk, accion):
    per = _periodo(request, pk, lock=request.method == "POST")
    payroll = _corrida(per, lock=request.method == "POST")
    if accion not in ("borrador", "calcular", "aprobar", "cerrar"):
        raise Http404
    if not _perm(request, "change_nomina" if accion in ("aprobar", "cerrar") else "add_nomina"):
        raise PermissionDenied
    if accion not in dict(_acciones(request, per, payroll)):
        return HttpResponse("Esta operación ya no está disponible. Consulte el período y su estado.", status=409)
    expected = {"aprobar": "APROBADA", "cerrar": "CERRADA"}.get(accion, "")
    if request.method == "POST":
        if (set(request.POST) - {"csrfmiddlewaretoken", "estado", "version"}
                or len(request.POST.getlist("estado")) > 1
                or request.POST.get("estado", "") != expected):
            return HttpResponse("Acción o estado incompatible.", status=400)
        if request.POST.getlist("version") != [_version_periodo(per, payroll)]:
            return HttpResponse("La nómina cambió. Revise los datos y confirme de nuevo.", status=409)
        if expected:
            return estado(request, payroll.pk)
        if accion == "calcular":
            return calcular(request, per.pk)
        draft = Nomina.objects.create(empresa=_e(request), periodo=per, numero=f"NOM-{per.pk:06d}", estado="BORRADOR")
        _audit(request, draft, "Borrador guardado sin cálculo.", after={"estado": draft.estado})
        messages.success(request, "Borrador guardado. Calcule cuando termine de revisar el período.")
        return redirect("nomina:periodo", pk=per.pk)
    return render(request, "nomina/confirmacion.html", {
        "titulo": dict(_acciones(request, per, payroll))[accion], "periodo": per, "corrida": payroll,
        "accion": accion, "version": _version_periodo(per, payroll), "objetivo": expected,
    })


def _version_periodo(per, payroll):
    # Un cálculo sustituye líneas. Detectar pestañas abiertas antes de recalcular.
    import hashlib
    from django.db.models import Max
    latest = payroll.detalles.aggregate(ultimo=Max("pk"))["ultimo"] if payroll else None
    values = (_fechas(per), list(per.empleados.order_by("pk").values_list("pk", flat=True)),
            payroll.pk if payroll else None, payroll.estado if payroll else None,
            payroll.snapshot_reglas if payroll else None, latest)
    return hashlib.sha256(repr(values).encode()).hexdigest()


@login_required
@require_POST
@gestion_humana_requerida("nomina.add_nomina")
@transaction.atomic
def calcular(request, periodo_id):
    period = _periodo(request, periodo_id, lock=True)
    current = _corrida(period, lock=True)
    if (period.estado != "ABIERTO" or period.fecha_pago_efectiva
            or (current and current.estado not in ("BORRADOR", "CALCULADA"))):
        return HttpResponse("Período no abierto o nómina confirmada. No puede recalcular.", status=409)
    if (set(request.POST) - {"estado", "version", "csrfmiddlewaretoken"}
            or len(request.POST.getlist("estado")) > 1 or request.POST.get("estado")):
        return HttpResponse("No se permite fijar valores o estados al calcular.", status=400)
    try:
        payroll = procesar_nomina(empresa=_e(request), periodo=period, usuario=request.user)
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
        return redirect("nomina:dashboard")
    _audit(request, payroll, "Nómina RD calculada o recalculada.", after={"total_neto": str(payroll.total_neto), "parametro": payroll.snapshot_reglas.get("version")})
    messages.success(request, "Nómina calculada con TSS, ISR y aportes patronales.")
    return redirect("nomina:detalle", payroll.pk)


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def detalle(request, pk):
    payroll = get_object_or_404(Nomina.objects.select_related("periodo__tipo"), empresa=_e(request), pk=pk)
    if payroll.periodo.empresa_id != _e(request).pk or payroll.periodo.tipo.empresa_id != _e(request).pk:
        raise Http404
    details = payroll.detalles.filter(empleado__empresa=_e(request)).select_related(
        "empleado__puesto", "empleado__departamento", "obligacion_pago"
    ).order_by("empleado__apellidos")
    return render(request, "nomina/detalle.html", {
        "nomina": payroll,
        "detalles": details,
        "acciones": _acciones(request, payroll.periodo, payroll),
        "puede_pagar": _perm(request, "registrar_pago_nomina"),
        "puede_reconocer": _perm(request, "reconocer_obligacion_pago"),
        "incidencias": payroll.incidencias_calculo.select_related("empleado").order_by("empleado__apellidos", "codigo"),
        "resumen_quincenal": resumen_ciclo_quincenal(payroll),
        "versiones": historial_informes(payroll),
    })


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def empleado_detalle(request, pk, detalle_id):
    payroll = get_object_or_404(Nomina, empresa=_e(request), pk=pk)
    detail = get_object_or_404(
        DetalleNominaEmpleado.objects.select_related("empleado__puesto", "nomina__periodo"),
        nomina = payroll, pk=detalle_id, empleado__empresa=_e(request),
        nomina__periodo__empresa = _e(request), nomina__periodo__tipo__empresa=_e(request),
    )
    obligation = ObligacionPagoNomina.objects.filter(
        empresa = _e(request), detalle_nomina=detail
    ).prefetch_related("pagos__historial").first()
    return render(request, "nomina/empleado_detalle.html", {
        "nomina": payroll,
        "detalle": detail,
        "lineas": detail.lineas.select_related("concepto"),
        "obligaciones": detail.aplicaciones_obligaciones.select_related("obligacion__concepto").order_by("obligacion__concepto__prioridad", "pk"),
        "obligacion_pago": obligation,
        "puede_pagar": _perm(request, "registrar_pago_nomina"),
        "puede_reconocer": _perm(request, "reconocer_obligacion_pago"),
    })


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def panel(request, pk, seccion):
    allowed = {"ingresos", "descuentos", "prestamos", "aportes", "volantes", "documentos"}
    if seccion not in allowed:
        return HttpResponse(status=404)
    payroll = get_object_or_404(Nomina.objects.select_related("periodo__tipo"), empresa=_e(request), pk=pk)
    details = payroll.detalles.select_related("empleado__puesto", "empleado__departamento").order_by("empleado__apellidos")
    lines = None
    if seccion in {"ingresos", "descuentos"}:
        line_type = "INGRESO" if seccion == "ingresos" else "DEDUCCION"
        lines = NovedadNomina.objects.filter(empresa=_e(request), periodo=payroll.periodo, concepto__tipo=line_type).select_related("empleado", "concepto")
    loans = PrestamoEmpleado.objects.filter(empresa=_e(request), cuotas_detalle__nomina=payroll).select_related("empleado").distinct() if seccion == "prestamos" else None
    return render(request, "nomina/panel.html", {"nomina": payroll, "seccion": seccion, "detalles": details, "lineas": lines, "prestamos_periodo": loans})


def _approved_version_is_current(payroll):
    snapshot = payroll.snapshot_reglas or {}
    if not snapshot.get("id"):
        # Un borrador legado sin referencia no debe obtener una versión inventada.
        return not snapshot.get("version")
    end = payroll.periodo.hasta
    selected = ParametroLegalNomina.objects.select_for_update().filter(
        empresa = payroll.empresa, pk=snapshot["id"], version=snapshot.get("version"),
    ).first()
    if not selected:
        return False
    current = ParametroLegalNomina.objects.filter(
        empresa = payroll.empresa, activo=True, vigente_desde__lte=end,
    ).filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=end)).order_by(
        "-vigente_desde", "-version"
    ).first()
    return current is not None and current.pk == selected.pk


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_nomina")
@transaction.atomic
def estado(request, pk):
    obj = get_object_or_404(Nomina.objects.select_for_update(), empresa=_e(request), pk=pk)
    # El permiso de cambio de la transición original no implica permiso de consulta.
    if obj.estado == "REVERSADA":
        return HttpResponse("Corrida revertida: solo se permite la consulta del histórico.", status=409)
    if obj.periodo.empresa_id != _e(request).pk or obj.periodo.tipo.empresa_id != _e(request).pk:
        raise Http404
    # CERRADO bloquea edición y cálculo; no impide finalizar una nómina previamente aprobada.
    if obj.periodo.estado != "ABIERTO" and not (
        obj.estado == "APROBADA" and obj.periodo.estado == "CERRADO" and request.POST.get("estado") == "CERRADA"
    ):
        return HttpResponse("El período no está abierto.", status=409)
    if (set(request.POST) - {"estado", "version", "csrfmiddlewaretoken"}
            or len(request.POST.getlist("estado")) != 1):
        return HttpResponse("Los importes y estados se validan en el servidor.", status=400)
    new = request.POST.get("estado", "").upper()
    transitions = {"CALCULADA": {"APROBADA"}, "APROBADA": {"CERRADA"}}
    if new not in transitions.get(obj.estado, set()):
        return HttpResponse("Transición no permitida.", status=400)
    if (new == "APROBADA" and obj.periodo.tipo.periodicidad.upper() == "QUINCENAL"
            and not obj.detalles.filter(empleado__empresa=obj.empresa).exists()):
        return HttpResponse("No puede aprobar una corrida vacía.", status=409)
    if obj.detalles.exclude(empleado__empresa_id=obj.empresa_id).exists():
        raise Http404
    if new == "APROBADA" and not _approved_version_is_current(obj):
        return HttpResponse("La versión de parámetros cambió. Recalcule antes de aprobar.", status=409)
    if new == "APROBADA" and (obj.requiere_revision or obj.incidencias_calculo.filter(bloqueante=True).exists()):
        return HttpResponse(
            "La nómina mantiene incidencias bloqueantes y no puede aprobarse.", status=409
        )
    previous = obj.estado
    obj.estado = new
    obj.save(update_fields=["estado"])
    if new == "CERRADA":
        finalize_payroll_loans(obj)
        finalize_payroll_obligations(obj)
    HistorialNomina.objects.create(nomina=obj, estado_anterior=previous, estado_nuevo=new)
    _audit(request, obj, "Estado de nómina actualizado.", {"estado": previous}, {"estado": new})
    return redirect("nomina:detalle", obj.pk)


@login_required
@gestion_humana_requerida("nomina.view_conceptonomina")
def conceptos(request):
    return render(request, "rrhh/workforce_list.html", {"titulo": "Conceptos de nómina", "objetos": ConceptoNomina.objects.filter(empresa=_e(request)).order_by("codigo"), "tipo": "conceptos"})


@login_required
@gestion_humana_requerida("nomina.add_conceptonomina")
def concepto_crear(request):
    form = ConceptoForm(request.POST or None, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.empresa = _e(request)
        obj.save()
        _audit(request, obj, "Concepto de nómina creado.")
        return redirect("nomina:conceptos")
    return render(request, "rrhh/form.html", {"form": form, "titulo": "Crear concepto de nómina"})


@login_required
@gestion_humana_requerida("nomina.add_novedadnomina")
def novedad_crear(request):
    naturaleza = request.GET.get("tipo", "").upper()
    payroll = None
    if request.GET.get("nomina"):
        payroll = get_object_or_404(Nomina.objects.select_related("periodo"), empresa=_e(request), pk=request.GET["nomina"])
    form = NovedadForm(request.POST or None, empresa=_e(request), naturaleza=naturaleza, initial={"periodo": payroll.periodo if payroll else None})
    if payroll:
        form.fields["periodo"].disabled = True
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.empresa, obj.estado = _e(request), "APROBADA"
        obj.save()
        _audit(request, obj, "Novedad de ingreso/descuento aprobada.")
        messages.success(request, "Novedad registrada. Recalcule la nómina abierta para aplicarla.")
        return redirect("nomina:panel", pk=payroll.pk, seccion="ingresos" if naturaleza == "INGRESO" else "descuentos") if payroll else redirect("nomina:dashboard")
    titulo = "Registrar ingreso adicional" if naturaleza == "INGRESO" else "Registrar descuento" if naturaleza == "DESCUENTO" else "Registrar novedad de nómina"
    return render(request, "rrhh/form.html", {"form": form, "titulo": titulo, "form_context": "nomina", "volver_url": reverse("nomina:panel", kwargs={"pk": payroll.pk, "seccion": "ingresos" if naturaleza == "INGRESO" else "descuentos"}) if payroll else reverse("nomina:dashboard")})


@login_required
@gestion_humana_requerida("nomina.view_liquidacionlaboral")
def prestaciones(request):
    objects = LiquidacionLaboral.objects.filter(empresa=_e(request)).select_related("empleado").order_by("-fecha")
    return render(request, "nomina/prestaciones.html", {"objetos": objects})


@login_required
@gestion_humana_requerida("nomina.add_liquidacionlaboral")
@transaction.atomic
def prestacion_crear(request):
    form = LiquidacionForm(request.POST or None, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.empresa, obj.fecha = _e(request), form.cleaned_data["fecha_salida"]
        obj.save()
        obj = calculate_settlement(settlement=obj)
        HistorialLaboral.objects.create(empleado=obj.empleado, accion="PRESTACIONES_CALCULADAS", snapshot={"liquidacion": obj.pk, "total": str(obj.total), "estado": obj.estado})
        _audit(request, obj, "Prestaciones laborales calculadas automáticamente.", after={"total": str(obj.total), "revision": obj.requiere_revision})
        return redirect("nomina:prestacion_detalle", obj.pk)
    return render(request, "rrhh/form.html", {"form": form, "titulo": "Calcular prestaciones laborales"})


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_liquidacionlaboral")
def prestacion_recalcular(request, pk):
    obj = get_object_or_404(LiquidacionLaboral, empresa=_e(request), pk=pk)
    try:
        calculate_settlement(settlement=obj)
        messages.success(request, "Prestaciones recalculadas.")
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
    return redirect("nomina:prestacion_detalle", pk)


@login_required
@gestion_humana_requerida("nomina.view_liquidacionlaboral")
def prestacion_detalle(request, pk):
    obj = get_object_or_404(LiquidacionLaboral.objects.select_related("empleado"), empresa=_e(request), pk=pk)
    return render(request, "nomina/prestacion_detalle.html", {"obj": obj, "desglose": obj.prestaciones.all()})


def _download(content, content_type, filename, inline=False):
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = f'{"inline" if inline else "attachment"}; filename="{filename}"'
    return response


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def exportar(request, pk):
    obj = get_object_or_404(Nomina, empresa=_e(request), pk=pk)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{obj.numero}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["Empleado", "Bruto", "AFP", "SFS", "ISR", "Otros descuentos", "Aportes patronales", "Neto"])
    for d in obj.detalles.select_related("empleado"):
        writer.writerow([d.empleado.codigo, d.ingresos, d.afp_empleado, d.sfs_empleado, d.isr, d.otros_descuentos, d.aportes, d.neto])
    return response


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def exportar_excel(request, pk):
    obj = get_object_or_404(Nomina.objects.select_related("periodo"), empresa=_e(request), pk=pk)
    return _download(payroll_xlsx(obj), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"{obj.numero}.xlsx")


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def nomina_pdf(request, pk):
    obj = get_object_or_404(Nomina.objects.select_related("periodo"), empresa=_e(request), pk=pk)
    return _download(payroll_pdf(obj), "application/pdf", f"{obj.numero}.pdf", inline=request.GET.get("download") != "1")


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def volante_pdf(request, pk, detalle_id):
    detail = get_object_or_404(DetalleNominaEmpleado.objects.select_related("nomina__empresa", "nomina__periodo", "empleado"), pk=detalle_id, nomina_id=pk, nomina__empresa=_e(request))
    return _download(payslip_pdf(detail), "application/pdf", f"volante-{detail.empleado.codigo}-{detail.nomina.numero}.pdf", inline=request.GET.get("download") != "1")


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def volantes_zip(request, pk):
    obj = get_object_or_404(Nomina.objects.select_related("periodo"), empresa=_e(request), pk=pk)
    return _download(payslips_zip(obj), "application/zip", f"volantes-{obj.numero}.zip")


@login_required
@gestion_humana_requerida("nomina.view_liquidacionlaboral")
def prestacion_pdf(request, pk):
    obj = get_object_or_404(LiquidacionLaboral.objects.select_related("empleado"), empresa=_e(request), pk=pk)
    return _download(settlement_pdf(obj), "application/pdf", f"prestaciones-{obj.empleado.codigo}.pdf", inline=request.GET.get("download") != "1")


@login_required
@gestion_humana_requerida("nomina.view_liquidacionlaboral")
def liquidacion_carta(request, pk):
    obj = get_object_or_404(LiquidacionLaboral.objects.select_related("empleado"), empresa=_e(request), pk=pk)
    return _download(settlement_pdf(obj, letter=True), "application/pdf", f"carta-liquidacion-{obj.empleado.codigo}.pdf", inline=request.GET.get("download") != "1")


@login_required
@gestion_humana_requerida("nomina.view_plantilladocumentorrhh")
def plantillas(request):
    return render(request, "nomina/plantillas.html", {"objetos": PlantillaDocumentoRRHH.objects.filter(empresa=_e(request)).order_by("tipo")})


@login_required
@gestion_humana_requerida("nomina.change_plantilladocumentorrhh")
def plantilla_editar(request, pk=None):
    obj = get_object_or_404(PlantillaDocumentoRRHH, empresa=_e(request), pk=pk) if pk else None
    form = PlantillaDocumentoForm(request.POST or None, instance=obj, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.empresa = _e(request)
        item.save()
        _audit(request, item, "Plantilla documental RRHH actualizada.")
        return redirect("nomina:plantillas")
    return render(request, "rrhh/form.html", {"form": form, "titulo": "Plantilla documental RRHH"})


@login_required
@gestion_humana_requerida("nomina.view_prestamoempleado")
def prestamos(request):
    objects = PrestamoEmpleado.objects.filter(empresa=_e(request)).select_related("empleado").order_by("-fecha", "-pk")
    return render(request, "nomina/prestamos.html", {"objetos": objects})


@login_required
@gestion_humana_requerida("nomina.add_prestamoempleado")
@transaction.atomic
def prestamo_crear(request):
    form = PrestamoForm(request.POST or None, request.FILES or None, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.empresa = _e(request)
        prepare_loan(obj, usuario=request.user)
        _audit(request, obj, "Préstamo o descuento creado.", after={"codigo": obj.codigo, "principal": str(obj.principal)})
        messages.success(request, "Préstamo registrado con saldo y calendario controlados.")
        return redirect("nomina:prestamo_detalle", obj.pk)
    return render(request, "rrhh/form.html", {"form": form, "titulo": "Nuevo préstamo o descuento"})


@login_required
@gestion_humana_requerida("nomina.view_prestamoempleado")
def prestamo_detalle(request, pk):
    obj = get_object_or_404(PrestamoEmpleado.objects.select_related("empleado"), empresa=_e(request), pk=pk)
    return render(request, "nomina/prestamo_detalle.html", {"obj": obj, "totales": loan_totals(obj), "historial": obj.cuotas_detalle.filter(estado="APLICADA").select_related("nomina").order_by("numero")})


@login_required
@gestion_humana_requerida("nomina.view_prestamoempleado")
def prestamo_pdf(request, pk):
    obj = get_object_or_404(PrestamoEmpleado.objects.select_related("empleado"), empresa=_e(request), pk=pk)
    return _download(loan_statement_pdf(obj), "application/pdf", f"estado-{obj.codigo}.pdf", inline=request.GET.get("download") != "1")


@login_required
@gestion_humana_requerida("nomina.view_plantilladocumentorrhh")
def documento_empleado(request, empleado_id, tipo):
    kind = tipo.upper()
    allowed = {"CONTRATO", "TEMPORAL", "LABORAL", "CONSULAR", "BANCARIA", "ANEXO", "EXPEDIENTE"}
    if kind not in allowed:
        return HttpResponse("Tipo documental no permitido.", status=404)
    employee = get_object_or_404(Empleado.objects.select_related("empresa", "puesto", "departamento", "centro", "supervisor"), empresa=_e(request), pk=empleado_id)
    document_request = None
    if request.GET.get("solicitud"):
        document_request = get_object_or_404(SolicitudDocumentoRRHH.objects.select_related("entidad_financiera"), empresa=_e(request), empleado=employee, pk=request.GET["solicitud"], tipo=kind)
    content = employee_document_pdf(employee, kind, document_request=document_request)
    if request.method == "POST":
        doc_type, _ = TipoDocumento.objects.get_or_create(empresa=_e(request), codigo=f"RRHH-{kind}", defaults={"nombre": f"Documento laboral {kind.title()}"})
        document = crear_documento_asociado(empresa=_e(request), objeto=employee, usuario=request.user, request=request,
            archivo=ContentFile(content, name=f"{kind.lower()}-{employee.codigo}.pdf"), titulo=f"{kind.title()} · {employee.nombres} {employee.apellidos}", tipo_documento=doc_type)
        _audit(request, employee, f"Documento laboral {kind} generado y archivado.", after={"documento_id": document.pk})
        if document_request:
            document_request.estado = "GENERADO"
            document_request.save(update_fields=["estado"])
        messages.success(request, "Documento generado y vinculado al expediente digital.")
        return redirect("documentos:detalle", document.pk)
    return _download(content, "application/pdf", f"{kind.lower()}-{employee.codigo}.pdf", inline=True)


@login_required
@gestion_humana_requerida("nomina.view_asignacionconceptoempleado")
def descuentos_configurados(request):
    objects = AsignacionConceptoEmpleado.objects.filter(empresa=_e(request)).select_related(
        "empleado", "concepto"
    ).order_by("empleado__apellidos", "prioridad", "pk")
    return render(request, "nomina/descuentos_configurados.html", {"objetos": objects})


@login_required
@gestion_humana_requerida("nomina.add_asignacionconceptoempleado")
@transaction.atomic
def descuento_configurar(request):
    form = AsignacionConceptoForm(request.POST or None, request.FILES or None, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.empresa = _e(request)
        item.creado_por = request.user
        item.full_clean()
        item.save()
        _audit(request, item, "Obligación mensual de nómina configurada.", after={
            "concepto": item.concepto.codigo,
            "distribucion": item.distribucion,
            "vigente_desde": item.vigente_desde.isoformat(),
        })
        return redirect("nomina:descuentos_configurados")
    return render(request, "rrhh/form.html", {
        "form": form,
        "titulo": "Configurar descuento mensual",
        "volver_url": reverse("nomina:descuentos_configurados"),
    })


@login_required
@gestion_humana_requerida("nomina.view_parametrolegalnomina")
def parametros(request):
    empresa = _e(request)
    ensure_offline_catalog(empresa)
    today = timezone.localdate()
    records = ParametroLegalNomina.objects.filter(empresa=empresa).order_by("-vigente_desde", "-version")
    current = records.filter(vigente_desde__lte=today, activo=True).filter(
        vigente_hasta__isnull=True
    ).first() or records.filter(vigente_desde__lte=today, vigente_hasta__gte=today, activo=True).first()
    programmed = records.filter(vigente_desde__gt=today, activo=True)
    consultations = ConsultaParametroOficial.objects.filter(empresa=empresa).prefetch_related("propuestas").order_by("-creado_en")[:10]
    return render(request, "nomina/parametros.html", {
        "vigente": current,
        "programados": programmed,
        "historial": records,
        "consultas": consultations,
    })


@login_required
@gestion_humana_requerida("nomina.add_parametrolegalnomina")
@transaction.atomic
def parametro_manual(request):
    form = ParametroLegalManualForm(request.POST or None, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.empresa = _e(request)
        latest = ParametroLegalNomina.objects.select_for_update().filter(
            empresa=item.empresa
        ).order_by("-version").first()
        item.version = (latest.version if latest else 0) + 1
        previous = ParametroLegalNomina.objects.select_for_update().filter(
            empresa=item.empresa,
            activo=True,
            vigente_desde__lt=item.vigente_desde,
        ).filter(
            vigente_hasta__isnull=True
        ).first() or ParametroLegalNomina.objects.select_for_update().filter(
            empresa=item.empresa,
            activo=True,
            vigente_desde__lt=item.vigente_desde,
            vigente_hasta__gte=item.vigente_desde,
        ).order_by("-vigente_desde").first()
        if previous:
            previous.vigente_hasta = item.vigente_desde - timedelta(days=1)
            previous.save(update_fields=("vigente_hasta",))
        item.procedencia = "MANUAL"
        item.estado_verificacion = "PENDIENTE"
        item.fuentes = [item.fuente_url or item.instrumento]
        item.responsable = request.user
        item.adoptado_en = timezone.now()
        item.contenido_hash = content_hash(normalized_parameter_payload(item))
        item.full_clean()
        item.save()
        _audit(request, item, "Versión manual de parámetros registrada.", after={"version": item.version, "vigencia": item.vigente_desde.isoformat()})
        return redirect("nomina:parametros")
    return render(request, "rrhh/form.html", {
        "form": form,
        "titulo": "Nueva versión manual de parámetros",
        "volver_url": reverse("nomina:parametros"),
    })


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_parametrolegalnomina")
def parametros_buscar(request):
    try:
        consultation = search_official_updates(empresa=_e(request), usuario=request.user)
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
        return redirect("nomina:parametros")
    _audit(request, consultation, "Fuentes oficiales de nómina consultadas.", after=consultation.resumen)
    return redirect("nomina:parametros_comparar", pk=consultation.pk)


@login_required
@gestion_humana_requerida("nomina.view_parametrolegalnomina")
def parametros_comparar(request, pk):
    consultation = get_object_or_404(
        ConsultaParametroOficial.objects.prefetch_related("propuestas"), empresa=_e(request), pk=pk
    )
    current = ParametroLegalNomina.objects.filter(
        empresa=_e(request), version=consultation.version_base
    ).first()
    return render(request, "nomina/parametros_comparar.html", {
        "consulta": consultation,
        "vigente": current,
        "propuestas": consultation.propuestas.order_by("fuente"),
    })


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_parametrolegalnomina")
def parametros_aplicar(request, pk):
    consultation = get_object_or_404(ConsultaParametroOficial, empresa=_e(request), pk=pk)
    try:
        parameter = apply_official_update(
            empresa=_e(request), consultation=consultation, usuario=request.user
        )
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
        return redirect("nomina:parametros_comparar", pk=pk)
    _audit(request, parameter, "Actualización oficial de parámetros adoptada.", after={"version": parameter.version})
    messages.success(request, f"Versión {parameter.version} adoptada sin reescribir históricos.")
    return redirect("nomina:parametros")


@login_required
@gestion_humana_requerida("nomina.view_regaliapascual")
def regalias(request):
    objects = RegaliaPascual.objects.filter(empresa=_e(request)).select_related("empleado").order_by("-anio", "empleado__apellidos")
    return render(request, "nomina/regalias.html", {"objetos": objects})


@login_required
@gestion_humana_requerida("nomina.add_regaliapascual")
@transaction.atomic
def regalia_calcular(request):
    form = RegaliaCalculoForm(request.POST or None, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        try:
            item = calculate_regalia(
                empresa=_e(request),
                employee=form.cleaned_data["empleado"],
                year=form.cleaned_data["anio"],
                improvement=form.cleaned_data["mejora_acordada"],
                project_december=form.cleaned_data["proyectar_diciembre"],
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            _audit(request, item, "Regalía anual calculada o revisada.", after={"anio": item.anio, "total": str(item.total_reconocido)})
            return redirect("nomina:regalia_detalle", pk=item.pk)
    return render(request, "rrhh/form.html", {
        "form": form,
        "titulo": "Calcular regalía pascual",
        "volver_url": reverse("nomina:regalias"),
    })


@login_required
@gestion_humana_requerida("nomina.view_regaliapascual")
def regalia_detalle(request, pk):
    item = get_object_or_404(RegaliaPascual.objects.select_related("empleado"), empresa=_e(request), pk=pk)
    obligation = ObligacionPagoNomina.objects.filter(
        empresa=_e(request), regalia=item
    ).prefetch_related("pagos__historial").first()
    return render(request, "nomina/regalia_detalle.html", {
        "obj": item,
        "fuentes": item.fuentes_detalle.order_by("cobertura_desde", "pk"),
        "versiones": historial_informes(item),
        "revision_historica": check_internal_consistency(obligation) if obligation and obligation.reconocida_en
        and request.user.has_perm("nomina.view_pagonomina") else None,
        "obligacion_pago": obligation,
        "ajuste": AjusteRegaliaForm(initial={
            "importe_anterior": obligation.importe_reconocido, "fecha": timezone.localdate(),
        }) if obligation and obligation.reconocida_en and obligation.estado != "BLOQUEADA"
        and request.user.has_perms(("nomina.change_regaliapascual", "nomina.reconocer_obligacion_pago",
                                    "contabilidad.contabilizar_asiento")) else None,
    })


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_regaliapascual")
def regalia_ajustar(request, pk):
    obligation = get_object_or_404(ObligacionPagoNomina, empresa=_e(request), regalia_id=pk)
    form = AjusteRegaliaForm(request.POST)
    if not form.is_valid():
        return HttpResponse("Compruebe importe, fecha, referencia y motivo del ajuste.", status=400)
    data = form.cleaned_data
    try:
        adjust_annual_entitlement(
            context=_operation_context(request), obligation=obligation, amount=data["importe"],
            expected=data["importe_anterior"], date=data["fecha"], reference=data["referencia"],
            reason=data["motivo"],
        )
    except ValidationError as error:
        return _service_error(request, error, "nomina:regalia_detalle", pk=pk)
    messages.success(request, "Ajuste contabilizado. No se modificaron los pagos ni el cálculo aprobado.")
    return redirect("nomina:regalia_detalle", pk=pk)


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_regaliapascual")
@transaction.atomic
def regalia_aprobar(request, pk):
    item = get_object_or_404(RegaliaPascual.objects.select_for_update(), empresa=_e(request), pk=pk)
    if item.requiere_revision:
        return HttpResponse("La proyección debe conciliarse antes de aprobar.", status=409)
    if item.estado == "CALCULADA":
        item.estado = "PENDIENTE_PAGO"
        item.aprobado_por = request.user
        item.aprobado_en = timezone.now()
        item.save(update_fields=("estado", "aprobado_por", "aprobado_en"))
        _audit(request, item, "Derecho anual de regalía aprobado; pago aún no registrado.", after={"estado": item.estado})
    return redirect("nomina:regalia_detalle", pk=item.pk)


@login_required
@gestion_humana_requerida("nomina.view_regaliapascual")
def regalia_documento(request, pk):
    item = get_object_or_404(RegaliaPascual.objects.select_related("empleado"), empresa=_e(request), pk=pk)
    return _download(
        regalia_pdf(item), "application/pdf", f"regalia-{item.anio}-{item.empleado.codigo}.pdf",
        inline=request.GET.get("download") != "1",
    )


@login_required
@gestion_humana_requerida("nomina.add_acumuladoinicialregalia")
@transaction.atomic
def acumulado_regalia_crear(request):
    form = AcumuladoInicialRegaliaForm(request.POST or None, request.FILES or None, empresa=_e(request))
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.empresa = _e(request)
        item.creado_por = request.user
        item.full_clean()
        item.save()
        _audit(request, item, "Acumulado inicial documentado para regalía.", after={"anio": item.anio, "importe": str(item.importe_elegible)})
        return redirect("nomina:regalias")
    return render(request, "rrhh/form.html", {
        "form": form,
        "titulo": "Registrar acumulado inicial de regalía",
        "volver_url": reverse("nomina:regalias"),
    })


def _service_error(request, error, redirect_name, **kwargs):
    messages.error(request, "; ".join(getattr(error, "messages", [str(error)])))
    return redirect(redirect_name, **kwargs)


@login_required
@require_POST
@gestion_humana_requerida("nomina.reconocer_obligacion_pago")
def reconocer_pago_nomina(request, pk, detalle_id):
    payroll = get_object_or_404(Nomina, empresa=_e(request), pk=pk)
    detail = get_object_or_404(
        DetalleNominaEmpleado, nomina=payroll, pk=detalle_id, empleado__empresa=_e(request),
        nomina__periodo__empresa=_e(request), nomina__periodo__tipo__empresa=_e(request),
    )
    try:
        obligation = ensure_payroll_obligation(context=_operation_context(request), detail=detail)
        obligation = recognize_obligation(context=_operation_context(request), obligation=obligation)
    except ValidationError as error:
        return _service_error(request, error, "nomina:empleado_detalle", pk=pk, detalle_id=detalle_id)
    if obligation.incidencia:
        messages.warning(request, obligation.incidencia)
    else:
        messages.success(request, "Obligación reconocida sin registrar todavía un pago.")
    return redirect("nomina:empleado_detalle", pk=pk, detalle_id=detalle_id)


@login_required
@require_POST
@gestion_humana_requerida("nomina.reconocer_obligacion_pago")
def reconocer_pago_regalia(request, pk):
    item = get_object_or_404(RegaliaPascual, empresa=_e(request), pk=pk)
    try:
        obligation = ensure_regalia_obligation(context=_operation_context(request), regalia=item)
        obligation = recognize_obligation(context=_operation_context(request), obligation=obligation)
    except ValidationError as error:
        return _service_error(request, error, "nomina:regalia_detalle", pk=pk)
    if obligation.incidencia:
        messages.warning(request, obligation.incidencia)
    else:
        messages.success(request, "Obligación de regalía reconocida; el pago sigue pendiente.")
    return redirect("nomina:regalia_detalle", pk=pk)


@login_required
@require_http_methods(["GET", "POST"])
@gestion_humana_requerida("nomina.registrar_pago_nomina")
def pago_crear(request, obligation_id):
    obligation = get_object_or_404(
        ObligacionPagoNomina.objects.select_related(
            "moneda", "empleado", "detalle_nomina__nomina", "regalia"
        ),
        pk=obligation_id, empresa=_e(request), empleado__empresa=_e(request),
    )
    if obligation.detalle_nomina_id:
        payroll = obligation.detalle_nomina.nomina
        if (payroll.empresa_id != obligation.empresa_id
                or payroll.periodo.empresa_id != obligation.empresa_id
                or payroll.periodo.tipo.empresa_id != obligation.empresa_id
                or obligation.detalle_nomina.empleado_id != obligation.empleado_id):
            raise Http404
    form = PagoNominaForm(
        request.POST or None, request.FILES or None, empresa=_e(request), obligacion=obligation,
        initial={"monto": obligation.saldo_pendiente, "fecha": timezone.localdate(),
                 "clave_idempotencia": str(uuid4())},
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            payment = register_payment(
                context=_operation_context(request, key=data["clave_idempotencia"]),
                obligation=obligation, amount=data["monto"], date=data["fecha"],
                method=data["metodo"], idempotency_key=data["clave_idempotencia"],
                reference=data["referencia"], account=data["cuenta"], cash=data["caja"],
                existing_movement=data["movimiento_existente"], support=data["soporte"],
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "Pago registrado y trazado en tesorería.")
            return redirect("nomina:pago_detalle", pk=payment.pk)
    return render(request, "nomina/pago_form.html", {"form": form, "obligacion": obligation})


@login_required
@gestion_humana_requerida("nomina.view_pagonomina")
def pago_detalle(request, pk):
    payment = get_object_or_404(
        PagoNomina.objects.select_related(
            "obligacion__empleado", "obligacion__detalle_nomina__nomina",
            "obligacion__regalia", "movimiento_tesoreria", "movimiento_reverso",
        ).prefetch_related("historial"),
        pk=pk, empresa=_e(request),
    )
    return render(request, "nomina/pago_detalle.html", {
        "cronologia": fechas_soporte(payment) if payment.obligacion.regalia_id else None,
        "pago": payment,
        "control": check_internal_consistency(payment.obligacion),
        "reversion_form": ReversionPagoNominaForm(),
        "linea_conciliada": payment.movimiento_tesoreria.lineas_extracto.filter(
            estado="CONCILIADA", importacion__empresa=_e(request),
        ).first() if payment.estado == "EFECTIVO" and payment.movimiento_tesoreria_id
        and payment.movimiento_tesoreria.conciliado and request.user.has_perm("nomina.conciliar_pago_nomina") else None,
        "conciliacion_form": ConciliacionPagoNominaForm(
            empresa=_e(request), pago=payment
        ) if payment.estado == "EFECTIVO" and payment.cuenta_id and payment.movimiento_tesoreria_id
        and not payment.movimiento_tesoreria.conciliado and request.user.has_perm("nomina.conciliar_pago_nomina") else None,
    })


@login_required
@require_POST
@gestion_humana_requerida("nomina.revertir_pago_nomina")
def pago_revertir(request, pk):
    payment = get_object_or_404(PagoNomina, pk=pk, empresa=_e(request))
    form = ReversionPagoNominaForm(request.POST)
    if form.is_valid():
        try:
            reverse_payment(
                context=_operation_context(request), payment=payment,
                reason=form.cleaned_data["motivo"],
            )
        except ValidationError as error:
            return _service_error(request, error, "nomina:pago_detalle", pk=pk)
        messages.success(request, "Pago revertido mediante movimientos compensatorios.")
    else:
        messages.error(request, "Indique un motivo válido para la reversión.")
    return redirect("nomina:pago_detalle", pk=pk)


@login_required
@require_POST
@gestion_humana_requerida("nomina.conciliar_pago_nomina")
def pago_conciliar(request, pk):
    payment = get_object_or_404(
        PagoNomina.objects.select_related("movimiento_tesoreria"), pk=pk, empresa=_e(request)
    )
    form = ConciliacionPagoNominaForm(request.POST, empresa=_e(request), pago=payment)
    if form.is_valid():
        try:
            reconcile_payment(
                context=_operation_context(request), payment=payment,
                reconciliation=form.cleaned_data["conciliacion"],
                statement_line_id=form.cleaned_data["linea_extracto"].pk,
            )
        except ValidationError as error:
            return _service_error(request, error, "nomina:pago_detalle", pk=pk)
        messages.success(request, "Pago conciliado con la línea bancaria seleccionada.")
    else:
        messages.error(request, "La conciliación o línea bancaria no es válida para este pago.")
    return redirect("nomina:pago_detalle", pk=pk)


@login_required
@require_POST
@gestion_humana_requerida("nomina.generar_comprobante_pago_nomina")
def pago_generar_documento(request, pk):
    payment = get_object_or_404(PagoNomina, pk=pk, empresa=_e(request))
    try:
        generate_payment_document(context=_operation_context(request), payment=payment)
    except ValidationError as error:
        return _service_error(request, error, "nomina:pago_detalle", pk=pk)
    messages.success(request, "Comprobante privado generado y conservado.")
    return redirect("nomina:pago_detalle", pk=pk)


@login_required
@require_POST
@gestion_humana_requerida("nomina.conciliar_pago_nomina")
def pago_desconciliar(request, pk):
    payment = get_object_or_404(PagoNomina, pk=pk, empresa=_e(request), estado="EFECTIVO")
    form = ReversionPagoNominaForm(request.POST)
    line_id = request.POST.get("linea_extracto", "")
    if form.is_valid() and line_id.isdecimal() and len(line_id) <= 18:
        try:
            unreconcile_payment(
                context=_operation_context(request), payment=payment, statement_line_id=int(line_id),
                reason=form.cleaned_data["motivo"],
            )
        except ValidationError as error:
            return _service_error(request, error, "nomina:pago_detalle", pk=pk)
        messages.success(request, "Correspondencia bancaria deshecha. No se ha revertido el pago.")
    else:
        messages.error(request, "Indique la línea conciliada y un motivo válido.")
    return redirect("nomina:pago_detalle", pk=pk)


@login_required
@gestion_humana_requerida("nomina.view_pagonomina")
def pago_documento(request, pk):
    payment = get_object_or_404(PagoNomina, pk=pk, empresa=_e(request))
    document = get_object_or_404(
        Documento, pk=payment.documento_id, empresa=_e(request), object_id=payment.pk,
        content_type__app_label="nomina", content_type__model="pagonomina",
    )
    return FileResponse(
        document.archivo.open("rb"), as_attachment=request.GET.get("download") == "1",
        filename=document.nombre_original,
    )


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_nomina")
def volante_archivar(request, pk, detalle_id):
    payroll = get_object_or_404(Nomina, pk=pk, empresa=_e(request))
    detail = get_object_or_404(DetalleNominaEmpleado, pk=detalle_id, nomina=payroll)
    try:
        archive_approved_payslip(context=_operation_context(request), detail=detail)
    except ValidationError as error:
        return _service_error(request, error, "nomina:empleado_detalle", pk=pk, detalle_id=detalle_id)
    messages.success(request, "Volante aprobado archivado desde su snapshot histórico.")
    return redirect("nomina:empleado_detalle", pk=pk, detalle_id=detalle_id)


@login_required
@gestion_humana_requerida("nomina.view_nomina")
def volante_archivado(request, pk, detalle_id):
    receipt = get_object_or_404(
        ReciboNomina.objects.select_related("detalle__nomina"),
        detalle_id=detalle_id, detalle__nomina_id=pk, detalle__nomina__empresa=_e(request),
    )
    return FileResponse(
        receipt.archivo.open("rb"), as_attachment=request.GET.get("download") == "1",
        filename=f"{receipt.numero}.pdf",
    )
