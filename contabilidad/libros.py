"""Lecturas de libros de la empresa efectiva, sin contabilizar por consulta."""
import csv
from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from catalogos.models import MonedaEmpresa
from conduces.services import obtener_empresa_usuario
from . import reportes
from .models import AsientoContable, CuentaContable


class Periodo(forms.Form):
    desde = forms.DateField(required=False, widget=forms.DateInput(attrs={"type":"date"}))
    hasta = forms.DateField(required=False, widget=forms.DateInput(attrs={"type":"date"}))
    moneda = forms.ModelChoiceField(queryset=MonedaEmpresa.objects.none(), required=False, empty_label="Todas · separadas por moneda")

    def __init__(self, data, *, empresa, libro):
        super().__init__(data if data or libro != "mayor" else None)
        self.fields["moneda"].queryset = MonedaEmpresa.objects.filter(empresa=empresa).select_related("moneda")
        self.fields["moneda"].label_from_instance = lambda m: m.moneda.codigo
        if libro == "mayor":
            self.fields["cuenta"] = forms.ModelChoiceField(
                queryset=CuentaContable.objects.filter(empresa=empresa, plan__empresa=empresa)
                .select_related("plan").order_by("plan__codigo", "codigo"), empty_label="Seleccione una cuenta",
            )
            self.fields["cuenta"].label_from_instance = lambda c: f"{c.plan.codigo} · {c.codigo} {c.nombre}"

    def clean(self):
        data = super().clean()
        if data.get("desde") and data.get("hasta") and data["desde"] > data["hasta"]:
            self.add_error("hasta", "El fin no puede preceder al inicio.")
        return data


def empresa_libros(request):
    empresa = obtener_empresa_usuario(request)
    if not empresa or not empresa.activa or not request.user.has_perm("contabilidad.view_asientocontable"):
        raise PermissionDenied
    return empresa


def _lectura_mayor(empresa, datos):
    cuenta = datos["cuenta"]
    filtros = dict(empresa=empresa, cuenta=cuenta.codigo, cuenta_id=cuenta.pk,
                   moneda=datos["moneda"], hasta=datos["hasta"])
    desde = datos["desde"]
    inicial = Decimal(0)
    if desde and desde > desde.min:
        for row in reportes.mayor(**dict(filtros, hasta=desde - timedelta(days=1))):
            inicial += Decimal(row["debito_base"]) - Decimal(row["credito_base"])
    movimientos = reportes.mayor(**filtros, desde=desde)
    saldo = inicial
    for row in movimientos:
        saldo += Decimal(row["debito_base"]) - Decimal(row["credito_base"])
        row["saldo_base"] = saldo
    return movimientos, inicial, saldo


def _url_origen(request, empresa, asiento):
    # Lista cerrada: nunca construir una URL a partir de la etiqueta o un PK sin origen.
    if (asiento.origen_tipo == "FACTURA_VENTA" and request.user.has_perm("comercial.view_facturaventa")
            and asiento.origen_id.isdecimal() and len(asiento.origen_id) < 19):
        from comercial.models import FacturaVenta
        doc = FacturaVenta.objects.filter(
            empresa=empresa, pk=int(asiento.origen_id), cliente__empresa=empresa,
        ).first()
        if doc:
            return reverse("comercial:factura_financiera", args=[doc.pk])


@login_required
@require_safe
def detalle_asiento(request, pk):
    empresa = empresa_libros(request)
    if not request.user.has_perm("contabilidad.view_lineaasientocontable"):
        raise PermissionDenied
    asiento = get_object_or_404(
        AsientoContable.objects.select_related("diario", "periodo", "moneda__moneda").filter(
            reportes.movimientos_de_libro(empresa)
        ),
        pk=pk, empresa=empresa, diario__empresa=empresa, periodo__empresa=empresa,
    )
    if asiento.moneda_id and asiento.moneda.empresa_id != empresa.pk:
        raise PermissionDenied
    lineas = list(asiento.lineas.select_related("cuenta", "cuenta__plan").order_by("pk"))
    if any(l.cuenta.empresa_id != empresa.pk or l.cuenta.plan.empresa_id != empresa.pk for l in lineas):
        raise PermissionDenied
    return render(request, "contabilidad/asiento.html", {
        "empresa": empresa, "asiento": asiento, "lineas": lineas,
        "origen": _url_origen(request, empresa, asiento),
        "filtros": request.GET.urlencode(),
    })


VISTAS = {
    "diario": ("Diario general", ("fecha","numero","concepto","origen_tipo","origen_id","divisa","debito","credito","tasa_cambio","debito_base","credito_base")),
    "mayor": ("Libro mayor", ("fecha","asiento","cuenta","nombre","divisa","debito","credito","tasa_cambio","debito_base","credito_base","saldo_base")),
    "balanza": ("Balanza de comprobación", ("cuenta__codigo","cuenta__nombre","cuenta__tipo","divisa","debito","credito")),
}


def _exportar(columnas, filas):
    respuesta = HttpResponse(content_type="text/csv; charset=utf-8")
    respuesta["Content-Disposition"] = 'attachment; filename="libro-contable.csv"'
    respuesta.write("\ufeff")
    writer = csv.writer(respuesta)
    writer.writerow(columnas)
    for fila in filas:
        values = []
        for campo in columnas:
            dato = str(fila[campo])
            if campo not in ("saldo_base","debito","credito","tasa_cambio","credito_base","debito_base") and dato.lstrip().startswith(("=", "+", "-", "@")):
                dato = "'" + dato
            values.append(dato)
        writer.writerow(values)
    return respuesta


@login_required
@require_safe
def libro(request, tipo):
    empresa = empresa_libros(request)
    titulo, columnas = VISTAS[tipo]
    if (tipo in ("mayor", "balanza") or request.GET.get("csv")) and not request.user.has_perm("contabilidad.view_lineaasientocontable"):
        raise PermissionDenied
    base = MonedaEmpresa.objects.filter(empresa=empresa, es_base=True).select_related("moneda").first()
    form = Periodo(request.GET, empresa=empresa, libro=tipo)
    ctx = {"empresa": empresa, "titulo": titulo, "tipo": tipo, "form": form,
           "base": base, "criterio": "El original y su reversión se muestran por separado, cada uno en su fecha contable."}
    if not form.is_bound or not form.is_valid() or not base:
        if request.GET.get("csv"):
            return HttpResponse("Revise el período, la moneda base y los filtros.", status=400)
        return render(request, "contabilidad/libro.html", ctx, status=400 if form.errors and request.GET else 200)

    datos = form.cleaned_data
    filtros = dict(empresa=empresa, desde=datos["desde"], hasta=datos["hasta"], moneda=datos["moneda"])
    codigos = {m.pk:m.moneda.codigo for m in MonedaEmpresa.objects.filter(empresa=empresa).select_related("moneda")}
    if tipo == "mayor":
        filas, ctx["inicio"], ctx["final"] = _lectura_mayor(empresa, datos)
    elif tipo == "diario":
        filas = reportes.diario(**filtros)
    else:
        filas = []
        for pk in ([datos["moneda"].pk] if datos["moneda"] else codigos):
            filas.extend(dict(row, moneda_id=pk) for row in reportes.saldos(**dict(filtros, moneda=pk)))
    for row in filas:
        row["divisa"] = codigos.get(row["moneda_id"] or base.pk, "No determinada")
    if request.GET.get("csv"):
        return _exportar(columnas, filas)
    ctx["filtros"] = "?" + request.GET.urlencode()
    ctx["pagina"] = Paginator(filas, 40).get_page(request.GET.get("page"))
    return render(request, "contabilidad/libro.html", ctx)


@login_required
@require_safe
def estados(request, tipo):
    empresa = empresa_libros(request)
    form = Periodo(request.GET, empresa=empresa, libro=tipo)
    estados = []
    if form.is_valid():
        datos = form.cleaned_data
        monedas = MonedaEmpresa.objects.filter(empresa=empresa).select_related("moneda")
        if datos["moneda"]:
            monedas = monedas.filter(pk=datos["moneda"].pk)
        servicio = reportes.estado_resultados if tipo == "estado_resultados" else reportes.balance_general
        for moneda in monedas:
            filtros = dict(empresa=empresa, desde=datos["desde"], hasta=datos["hasta"], moneda=moneda)
            if reportes.saldos(**filtros):
                estados.append((moneda.moneda.codigo, servicio(**filtros)))
    return render(request, "contabilidad/estados.html", {
        "empresa":empresa, "form":form, "estados":estados, "tipo":tipo,
        "titulo": "Estado de resultados" if tipo == "estado_resultados" else "Balance general",
    }, status=400 if form.errors else 200)
