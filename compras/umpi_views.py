from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Exists, F, OuterRef, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from catalogos.models import MonedaEmpresa
from comercial.models import CesionFactoring, CuentaPorCobrar
from conduces.decorators import modulo_requerido
from conduces.services import obtener_empresa_usuario
from contabilidad.models import AplicacionUMPI, LineaAplicacionUMPI
from core.application.operation_context import OperationContext
from compras.application.umpi import (
    anular_propuesta_umpi,
    aplicar_aplicacion_umpi,
    proponer_aplicacion_umpi,
    revertir_linea_umpi,
)
from compras.models import Proveedor
from compras.cartera import cuentas


def _empresa(request):
    empresa = obtener_empresa_usuario(request)
    if not empresa or not empresa.modulo_compras:
        raise PermissionDenied
    return empresa


def _lotes(empresa):
    inconsistentes = LineaAplicacionUMPI.objects.filter(aplicacion_id=OuterRef("pk")).exclude(
        cuenta_pagar__empresa=empresa, cuenta_pagar__proveedor_id=OuterRef("proveedor_id"),
        cuenta_pagar__factura_id=F("factura_proveedor_id"), cuenta_pagar__moneda_id=OuterRef("moneda_id"),
        factura_proveedor__empresa=empresa, factura_proveedor__proveedor_id=OuterRef("proveedor_id"),
        factura_proveedor__moneda_id=OuterRef("moneda_id"), moneda_id=OuterRef("moneda_id"),
    )
    return AplicacionUMPI.objects.filter(
        ~Exists(inconsistentes),
        empresa=empresa, proveedor__empresa=empresa, cuenta_cobrar__empresa=empresa,
        moneda__empresa=empresa, cuenta_cobrar__moneda_id=F("moneda_id"),
    ).exclude(
        Q(cesion_factoring__isnull=False) & ~Q(cesion_factoring__empresa=empresa)
        | Q(cuenta_cobrar__cliente__isnull=False) & ~Q(cuenta_cobrar__cliente__empresa=empresa)
        | Q(cuenta_cobrar__factura__isnull=False) & ~Q(cuenta_cobrar__factura__empresa=empresa)
        | Q(cuenta_cobrar__factura_historica__isnull=False) & ~Q(cuenta_cobrar__factura_historica__empresa=empresa)
    )


def _context(request):
    return OperationContext(
        empresa=_empresa(request),
        usuario=request.user,
        request=request,
        clave_idempotente=request.headers.get("Idempotency-Key", "")
        or request.POST.get("clave_idempotencia", ""),
    )


class AplicacionUMPIForm(forms.Form):
    proveedor = forms.ModelChoiceField(queryset=Proveedor.objects.none())
    cuenta_cobrar = forms.ModelChoiceField(queryset=CuentaPorCobrar.objects.none())
    moneda = forms.ModelChoiceField(queryset=MonedaEmpresa.objects.none())
    referencia = forms.CharField(max_length=100)
    periodo_referencia = forms.CharField(max_length=30, required=False)
    fecha_documento = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    soporte_referencia = forms.CharField(max_length=180, required=False)
    cesion_factoring = forms.ModelChoiceField(
        queryset=CesionFactoring.objects.none(), required=False
    )
    clave_idempotencia = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, empresa=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["proveedor"].queryset = Proveedor.objects.filter(
            empresa=empresa
        ).order_by("razon_social")
        self.fields["cuenta_cobrar"].label_from_instance = (
            lambda c: f"{c.numero_documento} · {c.moneda.moneda.codigo} · {c.saldo:,.2f}"
        )
        self.fields["cuenta_cobrar"].queryset = CuentaPorCobrar.objects.filter(
            empresa=empresa, saldo__gt=0, moneda__empresa=empresa, moneda__activa=True
        ).filter(Q(factura__empresa=empresa) | Q(factura_historica__empresa=empresa)).exclude(
            Q(cliente__isnull=False) & ~Q(cliente__empresa=empresa)
        ).exclude(estado__in=["COBRADA", "CANCELADA"]).select_related(
            "factura", "factura_historica__comprobante", "moneda__moneda"
        ).order_by("-fecha_emision", "-pk")
        self.fields["moneda"].queryset = MonedaEmpresa.objects.filter(
            empresa=empresa, activa=True
        ).select_related("moneda")
        self.fields["cesion_factoring"].label_from_instance = lambda obj: f"{obj.numero} · {obj.factor}"
        self.fields["cesion_factoring"].queryset = CesionFactoring.objects.filter(
            empresa=empresa, cuenta__empresa=empresa, moneda__empresa=empresa
        ).exclude(estado__in=["LIQUIDADA", "RECHAZADA", "CANCELADA"])

    def clean(self):
        cleaned = super().clean()
        cuenta = cleaned.get("cuenta_cobrar")
        cesion = cleaned.get("cesion_factoring")
        if cesion and cuenta and cesion.cuenta_id != cuenta.pk:
            self.add_error("cesion_factoring", "La cesión no corresponde a la CxC elegida.")
        return cleaned


def _cuentas_disponibles(request, empresa):
    qs = cuentas(empresa).filter(
        saldo__gt=0, bloqueada=False, moneda__activa=True
    ).exclude(estado__in=["PAGADA", "ANULADA"]).exclude(
        factura__estado__in=["PAGADA", "ANULADA"]
    ).order_by("proveedor__razon_social", "factura__numero", "pk")
    proveedor = request.POST.get("proveedor") or request.GET.get("proveedor")
    texto = request.GET.get("q", "").strip()
    if proveedor and proveedor.isascii() and proveedor.isdigit() and len(proveedor) <= 15:
        qs = qs.filter(proveedor_id=int(proveedor))
    if texto:
        qs = qs.filter(
            Q(factura__numero__icontains=texto)
            | Q(factura__ncf__icontains=texto)
            | Q(proveedor__razon_social__icontains=texto)
        )
    return Paginator(qs, 20).get_page(request.GET.get("page"))


@login_required
@modulo_requerido("modulo_compras")
@permission_required("contabilidad.view_compensacionp2p", raise_exception=True)
def aplicaciones_lista(request):
    empresa = _empresa(request)
    qs = _lotes(empresa).select_related(
        "proveedor", "cuenta_cobrar__factura", "cuenta_cobrar__factura_historica__comprobante"
    ).order_by("-pk")
    proveedor = request.GET.get("proveedor", "")
    if proveedor:
        if not proveedor.isascii() or not proveedor.isdigit() or len(proveedor) > 15:
            qs = qs.none()
        else:
            qs = qs.filter(proveedor_id=proveedor)
    estado = request.GET.get("estado", "").strip()
    if estado:
        qs = qs.filter(estado=estado)
    return render(
        request,
        "compras/umpi/lista.html",
        {"pagina": Paginator(qs, 25).get_page(request.GET.get("page")), "estado": estado},
    )


@login_required
@modulo_requerido("modulo_compras")
@permission_required("contabilidad.view_compensacionp2p", raise_exception=True)
def aplicacion_detalle(request, pk):
    aplicacion = get_object_or_404(
        _lotes(_empresa(request)).select_related(
            "proveedor", "cuenta_cobrar", "moneda__moneda", "cesion_factoring"
        ).prefetch_related("lineas__factura_proveedor", "lineas__compensacion"),
        pk=pk,
        empresa=_empresa(request),
    )
    return render(request, "compras/umpi/detalle.html", {"aplicacion": aplicacion})


@login_required
@modulo_requerido("modulo_compras")
@permission_required("contabilidad.aplicar_compensacion_p2p", raise_exception=True)
def aplicacion_crear(request):
    empresa = _empresa(request)
    initial = {"clave_idempotencia": str(uuid4())}
    proveedor = request.GET.get("proveedor", "")
    if proveedor.isascii() and proveedor.isdigit() and len(proveedor) <= 15:
        initial["proveedor"] = int(proveedor)
    cuenta_inicial = request.GET.get("cuenta_cobrar")
    if cuenta_inicial and cuenta_inicial.isascii() and cuenta_inicial.isdigit() and len(cuenta_inicial) <= 15:
        initial["cuenta_cobrar"] = int(cuenta_inicial)
    form = AplicacionUMPIForm(
        request.POST or None, empresa=empresa, initial=initial
    )
    pagina = _cuentas_disponibles(request, empresa)
    if request.method == "POST" and form.is_valid():
        seleccionadas = request.POST.getlist("cuenta_pagar_id")
        if any(not item.isascii() or not item.isdigit() or len(item) > 15 for item in seleccionadas):
            return HttpResponse("Selección no válida.", status=400)
        lineas = [
            {"cuenta_pagar_id": pk, "monto": request.POST.get(f"monto_{pk}", "")}
            for pk in seleccionadas
        ]
        try:
            obj = proponer_aplicacion_umpi(
                context=_context(request),
                proveedor_id=form.cleaned_data["proveedor"].pk,
                cuenta_cobrar_id=form.cleaned_data["cuenta_cobrar"].pk,
                moneda_id=form.cleaned_data["moneda"].pk,
                referencia=form.cleaned_data["referencia"],
                periodo_referencia=form.cleaned_data["periodo_referencia"],
                fecha_documento=form.cleaned_data["fecha_documento"],
                soporte_referencia=form.cleaned_data["soporte_referencia"],
                cesion_factoring_id=getattr(form.cleaned_data["cesion_factoring"], "pk", None),
                lineas=lineas,
                clave_idempotencia=form.cleaned_data["clave_idempotencia"],
            )
        except ObjectDoesNotExist:
            return HttpResponse(status=404)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("compras:umpi_detalle", pk=obj.pk)
    return render(
        request,
        "compras/umpi/form.html",
        {"form": form, "pagina_cxp": pagina, "filtros": request.GET},
        status=400 if request.method == "POST" and form.errors else 200,
    )


@login_required
@modulo_requerido("modulo_compras")
@permission_required("contabilidad.aplicar_compensacion_p2p", raise_exception=True)
@require_POST
def aplicacion_aplicar(request, pk):
    get_object_or_404(_lotes(_empresa(request)), pk=pk)
    try:
        aplicar_aplicacion_umpi(context=_context(request), aplicacion_id=pk)
    except ObjectDoesNotExist:
        return HttpResponse(status=404)
    except ValidationError as exc:
        return HttpResponse("; ".join(exc.messages), status=409, content_type="text/plain; charset=utf-8")
    return redirect("compras:umpi_detalle", pk=pk)


@login_required
@modulo_requerido("modulo_compras")
@permission_required("contabilidad.revertir_compensacion_p2p", raise_exception=True)
@require_POST
def linea_revertir(request, pk):
    get_object_or_404(_lotes(_empresa(request)), lineas__pk=pk)
    try:
        linea = revertir_linea_umpi(
            context=_context(request), linea_id=pk, motivo=request.POST.get("motivo", "")
        )
    except ValidationError as exc:
        return HttpResponse("; ".join(exc.messages), status=409, content_type="text/plain; charset=utf-8")
    return redirect("compras:umpi_detalle", pk=linea.aplicacion_id)


@login_required
@modulo_requerido("modulo_compras")
@permission_required("contabilidad.aplicar_compensacion_p2p", raise_exception=True)
@require_POST
def aplicacion_anular(request, pk):
    get_object_or_404(_lotes(_empresa(request)), pk=pk)
    try:
        anular_propuesta_umpi(
            context=_context(request), aplicacion_id=pk, motivo=request.POST.get("motivo", "")
        )
    except ValidationError as exc:
        return HttpResponse("; ".join(exc.messages), status=409, content_type="text/plain; charset=utf-8")
    return redirect("compras:umpi_detalle", pk=pk)
