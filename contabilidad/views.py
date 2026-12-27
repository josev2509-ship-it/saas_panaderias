from decimal import Decimal

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.db.models import Sum
from django.utils import timezone

from .models import (
    Socio,
    AporteSocio,
    DeudaSocio,
    Gasto,
    Factoring,
    PagoFactoring,
    CuentaPorPagar,
    CuentaPorCobrar,
    Presupuesto,
)


def decimal_cero(valor):
    return valor or Decimal("0.00")

@login_required
def dashboard_enterprise(request):
    from .libros import empresa_libros
    from .models import AsientoContable, PeriodoContable, DiarioContable, CuentaContable
    from catalogos.models import MonedaEmpresa

    empresa = empresa_libros(request)
    kpis = {
        "asientos": AsientoContable.objects.filter(empresa=empresa, estado="CONTABILIZADO").count(),
        "periodos": PeriodoContable.objects.filter(empresa=empresa, estado="ABIERTO").count(),
        "diarios": DiarioContable.objects.filter(empresa=empresa, activo=True).count(),
        "cuentas": CuentaContable.objects.filter(
            empresa=empresa, plan__empresa=empresa, activa=True, acepta_movimientos=True,
        ).count(),
    }
    return render(request, "contabilidad/dashboard_enterprise.html", {
        "empresa": empresa, "kpis": kpis,
        "moneda_base": MonedaEmpresa.objects.filter(empresa=empresa, es_base=True, activa=True).exists(),
    })


@login_required
def dashboard_contabilidad(request):
    # El tablero anterior agregaba documentos sin empresa: conservar la URL, no el agregado.
    return dashboard_enterprise(request)


@login_required
def socios(request):
    socios_qs = Socio.objects.all().order_by("nombre")
    return render(request, "contabilidad/socios.html", {"socios": socios_qs})


@login_required
def crear_socio(request):
    return HttpResponse("Crear socio pendiente")


@login_required
def aportes_socios(request):
    return HttpResponse("Aportes socios pendiente")


@login_required
def crear_aporte_socio(request):
    return HttpResponse("Crear aporte socio pendiente")


@login_required
def deudas_socios(request):
    return HttpResponse("Deudas socios pendiente")


@login_required
def crear_deuda_socio(request):
    return HttpResponse("Crear deuda socio pendiente")


@login_required
def gastos(request):
    from conduces.services import obtener_empresa_usuario
    from .models import FacturaProveedor
    from django.core.exceptions import PermissionDenied

    empresa = obtener_empresa_usuario(request)
    if not empresa or not empresa.activa or not request.user.has_perm("contabilidad.view_facturaproveedor"):
        raise PermissionDenied
    facturas_606 = FacturaProveedor.objects.filter(empresa=empresa).select_related(
        "proveedor", "moneda__moneda"
    ).order_by("-fecha", "-id")

    return render(
        request,
        "contabilidad/gastos.html",
        {
            "facturas_606": facturas_606
        }
    )


@login_required
def crear_gasto(request):
    return HttpResponse("Crear gasto pendiente")


@login_required
def exportar_606_excel(request):
    from openpyxl import Workbook
    from conduces.services import obtener_empresa_usuario
    from .models import FacturaProveedor
    from django.core.exceptions import PermissionDenied

    empresa = obtener_empresa_usuario(request)
    if not empresa or not empresa.activa or not request.user.has_perm("contabilidad.view_facturaproveedor"):
        raise PermissionDenied
    facturas = FacturaProveedor.objects.filter(empresa=empresa).select_related(
        "proveedor", "moneda__moneda"
    ).prefetch_related("retenciones_aplicadas").order_by("fecha", "id")
    periodo = request.GET.get("periodo", "").strip()
    if periodo:
        try:
            anio, mes = (int(value) for value in periodo.split("-", 1))
            facturas = facturas.filter(fecha__year=anio, fecha__month=mes)
        except (TypeError, ValueError):
            return HttpResponse("El período debe usar el formato AAAA-MM.", status=400)

    headers = (
        "RNC/Cédula", "Tipo ID", "Tipo Bienes y Servicios", "NCF", "NCF Modificado",
        "Fecha Comprobante", "Fecha Pago", "Monto Servicios", "Monto Bienes", "Total Facturado",
        "ITBIS Facturado", "ITBIS Retenido", "ITBIS Sujeto Proporcionalidad", "ITBIS Llevado al Costo",
        "ITBIS por Adelantar", "ITBIS Percibido", "Retención Renta", "ISR Percibido", "ISC",
        "Otros Impuestos/Tasas", "Propina Legal", "Forma de Pago",
    )

    def safe(value):
        text = "" if value is None else str(value)
        return "'" + text if text[:1] in "=+-@" else value

    book = Workbook(); sheet = book.active; sheet.title = "DGII 606"; sheet.append(headers)
    for factura in facturas:
        dgii = factura.dimensiones or {}
        identificacion = factura.proveedor.rnc_normalizado or factura.proveedor.rnc_identificacion
        tipo_id = {"JURIDICA": "1", "GUBERNAMENTAL": "1", "FISICA": "2", "EXTRANJERA": "3"}.get(factura.proveedor.tipo_persona, "")
        retenciones = list(factura.retenciones_aplicadas.exclude(estado__in=["ANULADA", "REVERTIDA", "RECHAZADA"]))
        itbis_retenido = sum((item.monto for item in retenciones if item.tipo == "ITBIS"), Decimal("0"))
        renta_retenida = sum((item.monto for item in retenciones if item.tipo == "ISR"), Decimal("0"))
        sheet.append(tuple(safe(value) for value in (
            identificacion, tipo_id, dgii.get("dgii_tipo_bienes_servicios", ""), factura.ncf,
            dgii.get("dgii_ncf_modificado", ""), factura.fecha.strftime("%Y%m%d"), dgii.get("dgii_fecha_pago", ""),
            dgii.get("dgii_servicios", 0), dgii.get("dgii_bienes", 0), factura.total, factura.impuesto,
            itbis_retenido, dgii.get("dgii_itbis_proporcionalidad", 0), dgii.get("dgii_itbis_costo", 0),
            dgii.get("dgii_itbis_adelantar", 0), dgii.get("dgii_itbis_percibido", 0), renta_retenida,
            dgii.get("dgii_isr_percibido", 0), dgii.get("dgii_isc", 0), dgii.get("dgii_otros_impuestos", factura.cargos),
            dgii.get("dgii_propina", 0), dgii.get("dgii_forma_pago", ""),
        )))
    sheet.freeze_panes = "A2"; sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = min(28, max(12, max(len(str(cell.value or "")) for cell in column) + 2))
    from io import BytesIO
    stream = BytesIO(); book.save(stream)
    response = HttpResponse(stream.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="DGII_606_{periodo or "todos"}.xlsx"'
    return response


@login_required
def factoring(request):
    from django.shortcuts import redirect
    _validar_acceso_factor(request)
    return redirect("comercial:o2c_full_lista", tipo="factoring")


def _validar_acceso_factor(request, permiso="view_cesionfactoring"):
    from django.core.exceptions import PermissionDenied
    from conduces.services import obtener_empresa_usuario
    empresa = obtener_empresa_usuario(request)
    if (not empresa or not empresa.activa or not empresa.modulo_facturacion
            or not request.user.has_perm("comercial." + permiso)):
        raise PermissionDenied


@login_required
def crear_factoring(request):
    from django.http import HttpResponseNotAllowed
    from django.shortcuts import redirect
    _validar_acceso_factor(request, "gestionar_factoring_o2c")
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET","HEAD"])
    return redirect("comercial:entidades_factor")


@login_required
def detalle_factoring(request, factoring_id):
    return _factoring_sin_origen(request)


@login_required
def registrar_pago_factoring(request, factoring_id):
    return _factoring_sin_origen(request)


def _factoring_sin_origen(request):
    _validar_acceso_factor(request)
    return HttpResponse(
        "Cesión histórica sin empresa u origen demostrable. No se reinterpretó el identificador.", status=409,
    )


@login_required
def cuentas_por_pagar(request):
    return _ruta_cxp_vigente(request)
def _ruta_cxp_vigente(request, *, permiso="view_cuentaporpagarenterprise", bloquear=False):
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse
    from django.urls import reverse
    from conduces.services import obtener_empresa_usuario
    from compras.cartera import query
    if not obtener_empresa_usuario(request) or not request.user.has_perm("contabilidad." + permiso):
        raise PermissionDenied
    if bloquear or request.method not in {"GET", "HEAD"}:
        return HttpResponse("Registro histórico sin vínculo empresarial inequívoco. Operación bloqueada.", status=409)
    params = query(request, ("estado", "proveedor", "page"))
    return redirect(reverse("core:enterprise_cxp") + ("?" + params if params else ""))


@login_required
def crear_cuenta_por_pagar(request):
    return _ruta_cxp_vigente(request, permiso="add_cuentaporpagarenterprise", bloquear=True)


@login_required
def registrar_pago_cxp(request, cuenta_id):
    return _ruta_cxp_vigente(request, permiso="change_cuentaporpagar", bloquear=True)


@login_required
def cuentas_por_cobrar(request):
    cuentas = CuentaPorCobrar.objects.all().order_by("fecha_vencimiento")
    return render(request, "contabilidad/cuentas_por_cobrar.html", {"cuentas": cuentas})


@login_required
def crear_cuenta_por_cobrar(request):
    return HttpResponse("Crear cuenta por cobrar pendiente")


@login_required
def registrar_cobro_cxc(request, cuenta_id):
    return HttpResponse(f"Cobro CXC {cuenta_id}")


@login_required
def presupuesto(request):
    presupuestos = Presupuesto.objects.all().order_by("-año")
    return render(request, "contabilidad/presupuesto.html", {"presupuestos": presupuestos})


@login_required
def crear_presupuesto(request):
    return HttpResponse("Crear presupuesto pendiente")


@login_required
def reportes_financieros(request):
    from .libros import empresa_libros
    return render(request, "contabilidad/reportes_financieros.html", {"empresa": empresa_libros(request)})


@login_required
def estado_resultados(request):
    from .libros import estados
    return estados(request, "estado_resultados")


@login_required
def balance_general(request):
    from .libros import estados
    return estados(request, "balance_general")


@login_required
def flujo_efectivo(request):
    return redirect("core:enterprise_treasury")


@login_required
def reporte_cuentas_por_cobrar(request):
    from django.shortcuts import redirect
    return redirect("core:enterprise_cxc")


@login_required
def reporte_cuentas_por_pagar(request):
    return _ruta_cxp_vigente(request)
from django.shortcuts import render, redirect

from .models import (
    Factura606,
    Proveedor,
)

from .forms import (
    Factura606Form,
    ProveedorForm,
)


# =====================================================
# FACTURAS 606
# =====================================================

@login_required
def lista_facturas_606(request):
    return gastos(request)


@login_required
def crear_factura_606(request):
    if request.method == "POST":
        form = Factura606Form(request.POST)

        if form.is_valid():
            form.save()
            return redirect("contabilidad:facturas_606")
    else:
        form = Factura606Form()

    return render(
        request,
        "contabilidad/crear_factura_606.html",
        {
            "form": form
        }
    )


# =====================================================
# PROVEEDORES
# =====================================================

def lista_proveedores(request):

    proveedores = Proveedor.objects.all()

    return render(
        request,
        "contabilidad/proveedores.html",
        {
            "proveedores": proveedores
        }
    )


def crear_proveedor(request):

    form = ProveedorForm(
        request.POST or None
    )

    if form.is_valid():

        form.save()

        return redirect(
            "contabilidad:proveedores"
        )

    return render(
        request,
        "contabilidad/crear_proveedor.html",
        {
            "form": form
        }
    )
