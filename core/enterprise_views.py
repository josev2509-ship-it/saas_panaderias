from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from openpyxl import Workbook
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

from catalogos.models import MonedaEmpresa
from comercial.models_o2c4 import CesionFactoring, CuentaPorCobrar
from compras.application.financial import aprobar_solicitud_y_orden, crear_solicitud_pago, pagar_orden
from compras.models import Proveedor
from compras import consultas_08a as cartera_web
from compras import cartera as lectura_cxp
from contabilidad.models import CuentaPorPagarEnterprise, FacturaProveedor, SolicitudPago
from core.application.operation_context import OperationContext
from core.models import EventoDominio
from tesoreria.models import ConciliacionBancaria, CuentaBancariaEmpresa, FlujoCajaProyectado, MovimientoTesoreria
from conduces.services import obtener_empresa_usuario
from conduces.tenant_context import es_admin_empresa


MODULES = {
    "ventas": ("Venta General", "Clientes, cotizaciones, pedidos, facturación, cobros y entregas.", [
        ("Clientes", "Gestión y expediente 360", "comercial:clientes_lista"), ("Cotizaciones", "Propuestas comerciales", "comercial:cotizaciones_lista"),
        ("Pedidos y ventas", "Ciclo comercial", "comercial:pedidos_lista"), ("Facturación", "Emisión y documentos", "facturacion"),
        ("Cuentas por cobrar", "Saldos, aging y cobros", "core:enterprise_cxc"), ("Rutas y entregas", "Conduces y despachos", "buscar_conduces"),
        ("Reportes", "Indicadores comerciales", "comercial:o2c_reportes")]),
    "inabie": ("Gestión INABIE", "Centros, menús, recetas, entregas, relaciones y facturación.", [
        ("Centros educativos", "Matrícula, raciones y ubicación", "lista_centros"), ("Menús", "Programación alimentaria", "carga_menu"),
        ("Recetas", "Composición y costos", "inventario:recetas_lista"), ("Conduces y entregas", "Evidencia operativa", "buscar_conduces"),
        ("Relaciones", "Relaciones diarias y generales", "buscar_conduces"), ("Facturación INABIE", "Facturas y comprobantes", "facturacion"),
        ("Mapa y rutas", "Cobertura geográfica", "mapa_centros"), ("Reportes", "Resumen INABIE", "core:actividad")]),
    "inventario": ("Inventario y Producción", "Existencias, movimientos, producción y necesidades.", [
        ("Productos y materias primas", "Catálogo operativo", "inventario:productos"), ("Inventario", "Disponibilidad y alertas", "inventario:dashboard"),
        ("Entradas y salidas", "Movimientos trazables", "inventario:movimientos"), ("Producción", "Órdenes y avance", "inventario:produccion_dashboard"),
        ("Necesidades de materiales", "Requerimientos", "inventario:necesidades_materia_prima"), ("Recetas de producción", "Fórmulas versionadas", "inventario:recetas_lista"),
        ("Reportes", "Inventario y producción", "inventario:dashboard")]),
}


def _empresa(request):
    return obtener_empresa_usuario(request)


def _ctx(request):
    return OperationContext(empresa=_empresa(request), usuario=request.user, request=request, clave_idempotente=request.headers.get("Idempotency-Key") or f"enterprise:{request.path}:{timezone.now().timestamp()}")


def _audit(request, action, obj, before=None, after=None):
    EventoDominio.objects.create(empresa=_empresa(request), tipo_evento=f"Enterprise{action}", agregado_tipo=obj._meta.label, agregado_id=str(obj.pk), referencia=str(obj), clave_idempotente=f"web:{action}:{obj._meta.label_lower}:{obj.pk}:{timezone.now().timestamp()}", payload={"schema_version": 1, "antes": before or {}, "despues": after or {}}, estado="PROCESADO", creado_por=request.user)


@login_required
def module_hub(request, module):
    if module == "administracion":
        empresa = _empresa(request)
        cards = []
        if es_admin_empresa(request.user, empresa):
            cards.extend([
                ("Empresa", "Datos y preferencias de la empresa", "mi_empresa"),
                ("Usuarios", "Accesos limitados a la empresa activa", "mi_empresa"),
                ("Suscripción y módulos", "Estado de la cuenta empresarial", "cuenta_estado"),
            ])
        if request.user.has_perm("core.view_transaction_engine"):
            cards.append(("Motor transaccional y auditoría", "Diagnóstico técnico autorizado", "core:motor_dashboard"))
        if request.user.has_perm("core.manage_document_sequences"):
            cards.append(("Numeraciones", "Secuencias documentales", "core:secuencias"))
        if not cards:
            raise PermissionDenied
        return render(request, "core/enterprise/module_hub.html", {
            "empresa": empresa,
            "module": module,
            "title": "Administración",
            "description": "Configuración empresarial y herramientas técnicas autorizadas.",
            "cards": cards,
        })
    if module not in MODULES:
        return HttpResponse(status=404)
    title, description, cards = MODULES[module]
    return render(request, "core/enterprise/module_hub.html", {"empresa": _empresa(request), "module": module, "title": title, "description": description, "cards": cards})


@login_required
def finance_dashboard(request):
    e = _empresa(request); today = timezone.localdate(); month = today.replace(day=1)
    ver_cxp = request.user.has_perm(lectura_cxp.VER_CXP)
    cxp = lectura_cxp.cuentas(e).filter(saldo__gt=0).exclude(estado__in=lectura_cxp.CERRADAS) if ver_cxp else None
    cxc = CuentaPorCobrar.objects.filter(empresa=e, saldo__gt=0)
    banks = CuentaBancariaEmpresa.objects.filter(empresa=e, activa=True)
    projected = FlujoCajaProyectado.objects.filter(empresa=e, fecha__gte=today).aggregate(v=Sum("monto"))["v"] or 0
    kpis = [("Cuentas por cobrar", cxc.aggregate(v=Sum("saldo"))["v"] or 0), ("Saldo bancos", banks.aggregate(v=Sum("saldo"))["v"] or 0), ("Flujo proyectado", projected)]
    if ver_cxp:
        kpis.append(("Obligaciones vencidas", cxp.filter(vence_el__lt=today).count()))
    return render(request, "core/enterprise/finance_dashboard.html", {
        "empresa": e, "kpis": kpis, "ver_cxp": ver_cxp,
        "totales": lectura_cxp.totales(cxp) if ver_cxp else (),
        "programados": SolicitudPago.objects.filter(
            empresa=e, cuenta__in=cxp, fecha_prevista__range=(today, today + timedelta(days=30)),
            estado__in=["PENDIENTE_APROBACION", "APROBADA"],
        ).values("cuenta__moneda__moneda__codigo").annotate(importe=Sum("monto")) if ver_cxp else (),
    })


def _aging(qs):
    groups = ((["CORRIENTE", "1_30"], "0-30 días"), (["31_60"], "31-60"), (["61_90"], "61-90"), (["91_120"], "91-120"), (["MAS_120"], "Más de 120"))
    return [(label, qs.filter(bucket_aging__in=keys).aggregate(v=Sum("saldo"))["v"] or 0) for keys, label in groups]


@login_required
@permission_required("contabilidad.view_cuentaporpagarenterprise", raise_exception=True)
def cxp_list(request):
    return cartera_web.listar_cxp(request)


@login_required
@permission_required("contabilidad.view_cuentaporpagarenterprise", raise_exception=True)
def cxp_detail(request, pk):
    return cartera_web.detalle_cxp(request, pk)


@login_required
@permission_required("contabilidad.add_solicitudpago", raise_exception=True)
def payment_create(request, pk=None):
    from compras.operaciones_08a import registrar_pago
    return registrar_pago(request, pk)


@login_required
@permission_required("contabilidad.add_solicitudpago", raise_exception=True)
def payment_multiple(request):
    from compras.operaciones_08a import pago_multiple
    return pago_multiple(request)


@login_required
@permission_required("contabilidad.add_solicitudpago", raise_exception=True)
def payment_schedule(request):
    e = _empresa(request); accounts = CuentaPorPagarEnterprise.objects.filter(empresa=e, saldo__gt=0); banks = CuentaBancariaEmpresa.objects.filter(empresa=e, activa=True)
    if request.method == "POST":
        account = get_object_or_404(accounts, pk=request.POST.get("cuenta")); bank_id = request.POST.get("cuenta_prevista")
        obj = crear_solicitud_pago(context=_ctx(request), cuenta_id=account.pk, monto=request.POST.get("monto")); obj.fecha_prevista = request.POST.get("fecha_prevista"); obj.prioridad = request.POST.get("prioridad", "MEDIA"); obj.cuenta_prevista = get_object_or_404(banks, pk=bank_id) if bank_id else None; obj.observacion = request.POST.get("observacion", ""); obj.estado = "PROGRAMADO"; obj.save(update_fields=["fecha_prevista", "prioridad", "cuenta_prevista", "observacion", "estado"]); _audit(request, "PagoProgramado", obj, after={"fecha": str(obj.fecha_prevista), "monto": str(obj.monto)}); return redirect("core:enterprise_payment_schedule")
    scheduled = SolicitudPago.objects.filter(empresa=e, estado__in=["PROGRAMADO", "APROBADO", "PAGADO", "CANCELADO"]).select_related("cuenta__proveedor", "cuenta__factura", "cuenta_prevista")
    return render(request, "core/enterprise/payment_schedule.html", {"empresa": e, "cuentas": accounts, "banks": banks, "scheduled": scheduled.order_by("fecha_prevista")})


@login_required
@permission_required("comercial.view_cuentaporcobrar", raise_exception=True)
def cxc_list(request):
    e = _empresa(request); qs = CuentaPorCobrar.objects.filter(empresa=e).select_related("cliente", "factura", "moneda__moneda"); today = timezone.localdate(); open_qs = qs.filter(saldo__gt=0)
    kpis = [("Total por cobrar", open_qs.aggregate(v=Sum("saldo"))["v"] or 0), ("Vencido", open_qs.filter(fecha_vencimiento__lt=today).aggregate(v=Sum("saldo"))["v"] or 0), ("Por vencer", open_qs.filter(fecha_vencimiento__gte=today).aggregate(v=Sum("saldo"))["v"] or 0), ("Facturas cedidas", qs.filter(estado="CEDIDA_FACTORING").count()), ("Cobrado mes", 0)]
    return render(request, "core/enterprise/cxc_list.html", {"empresa": e, "cuentas": qs.order_by("fecha_vencimiento"), "kpis": kpis, "aging": _aging(open_qs), "today": today})


@login_required
def treasury(request):
    e = _empresa(request)
    return render(request, "core/enterprise/treasury.html", {"empresa": e, "banks": CuentaBancariaEmpresa.objects.filter(empresa=e), "movements": MovimientoTesoreria.objects.filter(empresa=e).select_related("cuenta", "caja")[:100], "reconciliations": ConciliacionBancaria.objects.filter(empresa=e)[:20], "flows": FlujoCajaProyectado.objects.filter(empresa=e).order_by("fecha")[:100], "factorings": CesionFactoring.objects.filter(empresa=e)[:50]})


@login_required
@permission_required("contabilidad.view_cuentaporpagarenterprise", raise_exception=True)
def cxp_export(request, fmt):
    from django.http import Http404
    from reportlab.lib.utils import simpleSplit

    if fmt not in {"pdf", "xlsx"}:
        raise Http404
    empresa = lectura_cxp.empresa_actual(request, lectura_cxp.VER_CXP)
    params = lectura_cxp.filtros(request)
    qs = lectura_cxp.por_saldo(lectura_cxp.filtrar(lectura_cxp.cuentas(empresa), params), params)
    rows = qs.prefetch_related("movimientos").order_by("vence_el", "pk")
    headers = ["Proveedor", "Factura", "Vencimiento", "Moneda", "Original", "Notas", "Pagos aplicados",
               "Compensaciones", "Otros", "Reversos", "Saldo", "Estado", "Control"]
    data = []
    for x in rows.iterator(chunk_size=250):
        r = lectura_cxp.resumen(x)
        data.append([x.proveedor.razon_social, x.factura.numero, x.vence_el or "Sin vencimiento registrado",
                     x.moneda.moneda.codigo, r["original"], r["ajustes"], r["pagos"], r["compensaciones"],
                     r["otros"], r["reversos"], x.saldo, lectura_cxp.estado_saldo(x), " · ".join(r["alertas"])])
    stream = BytesIO()
    if fmt == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Cuentas por pagar"
        ws.append(headers)
        for row in data:
            ws.append([("'" + x if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@")) else x)
                       for x in row])
        wb.save(stream)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        pdf = Canvas(stream, pagesize=letter)
        y = 750
        pdf.setFont("Helvetica", 9)
        for row in data:
            for line in simpleSplit("    ·    ".join(f"{h}: {v}" for h, v in zip(headers, row) if v != ""),
                                    "Helvetica", 9, 530):
                if y < 47:
                    pdf.showPage()
                    pdf.setFont("Helvetica", 9)
                    y = 750
                pdf.drawString(40, y, line)
                y -= 13
            y -= 8
        pdf.save()
        mime = "application/pdf"
    return HttpResponse(stream.getvalue(), content_type=mime,
                        headers={"Content-Disposition": f'attachment; filename="cuentas_por_pagar.{fmt}"'})
