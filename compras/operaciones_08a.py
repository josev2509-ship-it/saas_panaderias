"""Adaptadores web de los recorridos de factura y pago; sin cálculos de contabilización."""
from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from contabilidad.models import CuentaPorPagarEnterprise, OrdenPago
from core.application.idempotency import begin, complete
from core.application.operation_context import OperationContext
from core.domain.exceptions import IdempotencyConflict
from tesoreria.models import CuentaBancariaEmpresa, MovimientoTesoreria

from . import cartera
from .application.financial import (
    aprobar_solicitud_y_orden, crear_factura_proveedor, crear_solicitud_pago,
    pagar_orden, revertir_pago, validar_e_integrar_factura,
)
from .consultas_08a import pagina
from .forms_p2p import FacturaProveedorForm
from .models import OrdenCompraEnterprise, RecepcionCompra


def contexto(request, empresa, key):
    return OperationContext(empresa=empresa, usuario=request.user, request=request,
                            clave_idempotente=str(key), referencia=request.path)


def permiso(request, *permissions):
    if not request.user.has_perms(permissions):
        raise PermissionDenied


def error_form(form, error):
    if isinstance(error, ValidationError):
        form.add_error(None, "; ".join(error.messages))
    elif isinstance(error, IdempotencyConflict):
        form.add_error(None, "La operación ya fue registrada con otros datos o continúa en proceso.")
    else:
        form.add_error(None, "La selección dejó de estar disponible. Revise el documento y su estado.")


class PagoCuentaForm(forms.Form):
    operacion = forms.UUIDField(widget=forms.HiddenInput)
    cuenta = forms.ModelChoiceField(queryset=CuentaPorPagarEnterprise.objects.none(), label="Obligación")
    monto = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"), label="Importe a aplicar")
    cuenta_bancaria = forms.ModelChoiceField(queryset=CuentaBancariaEmpresa.objects.none(), label="Banco de origen")
    metodo = forms.ChoiceField(choices=[m for m in OrdenPago.METODOS if m[0] in {"TRANSFERENCIA", "CHEQUE", "DEPOSITO"}])
    referencia = forms.CharField(max_length=80, label="Referencia bancaria", help_text="Use la referencia del desembolso real.")

    def __init__(self, *args, empresa, selected, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cuenta"].queryset = pendientes(empresa)
        self.fields["cuenta"].label_from_instance = lambda c: (
            f"{c.proveedor.razon_social} · {c.factura.numero} · {c.moneda.moneda.codigo} {c.saldo:,.2f}"
        )
        banks = CuentaBancariaEmpresa.objects.filter(
            empresa=empresa, moneda__empresa=empresa, activa=True, moneda__activa=True
        ).select_related("moneda__moneda")
        if selected:
            self.fields["cuenta"].widget = forms.HiddenInput()
            banks = banks.filter(moneda=selected.moneda)
        self.fields["cuenta_bancaria"].queryset = banks
        self.fields["cuenta_bancaria"].label_from_instance = (
            lambda c: f"{c.banco} · {c.numero_enmascarado} · {c.moneda.moneda.codigo}"
        )

    def clean(self):
        data = super().clean()
        account, bank = data.get("cuenta"), data.get("cuenta_bancaria")
        if account and bank and account.moneda_id != bank.moneda_id:
            self.add_error("cuenta_bancaria", "El banco debe utilizar la moneda del documento.")
        return data


def pendientes(empresa):
    return cartera.cuentas(empresa).filter(
        saldo__gt=0, bloqueada=False, moneda__activa=True, factura__estado__in=cartera.PAGABLES,
    ).exclude(estado__in=cartera.CERRADAS)


@transaction.atomic
def _aplicar(request, empresa, datos, key):
    """La clave de Tesorería incluye la orden. Reservar antes de crear otra solicitud."""
    ctx = contexto(request, empresa, key)
    record, created = begin(context=ctx, operation="compras.registrar_pago", payload={
        "usuario": request.user.pk, "cuenta": datos["cuenta"].pk, "banco": datos["cuenta_bancaria"].pk,
        "importe": str(datos["monto"].quantize(Decimal(".01"))), "referencia": datos["referencia"],
        "metodo": datos["metodo"],
    })
    if not created:
        if not record.resultado_referencia:
            raise ValidationError("La operación anterior requiere revisión.")
        return int(record.resultado_referencia)
    account = pendientes(empresa).select_for_update(of=("self",)).get(pk=datos["cuenta"].pk)
    if datos["monto"] > account.saldo:
        raise ValidationError("El importe supera el saldo disponible.")
    bank = CuentaBancariaEmpresa.objects.select_for_update().get(
        empresa=empresa, pk=datos["cuenta_bancaria"].pk, activa=True, moneda_id=account.moneda_id,
    )
    solicitud = crear_solicitud_pago(context=ctx, cuenta_id=account.pk, monto=datos["monto"])
    orden = aprobar_solicitud_y_orden(context=ctx, solicitud_id=solicitud.pk)
    pagar_orden(context=ctx, orden_id=orden.pk, cuenta_bancaria=bank, monto=datos["monto"],
                referencia=datos["referencia"], metodo=datos["metodo"])
    complete(record, result_reference=orden.pk)
    return orden.pk


@require_http_methods(["GET", "POST"])
def registrar_pago(request, pk):
    e = cartera.empresa_actual(request, cartera.VER_CXP)
    permiso(request, cartera.PAGAR)
    if request.method == 'POST' and 'cuentas' in request.POST:
        raise Http404
    if request.method == "POST":
        raw = request.POST.get("cuenta", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 16 or (pk is not None and int(raw) != pk):
            raise Http404
        pk = int(raw)
        # Una ruta específica nunca cambia de empresa ni de obligación por POST.
    selected = get_object_or_404(cartera.cuentas(e), pk=pk) if pk is not None else None
    if request.method == "GET" and selected and not cartera.puede_pagar(selected):
        return redirect("core:enterprise_cxp_detail", pk=pk)
    key = request.headers.get("Idempotency-Key") or request.POST.get("operacion")
    if key and (len(key) > 160 or not key.strip()):
        return HttpResponseBadRequest("Referencia de operación inválida.")
    initial = {"operacion": uuid4()}
    if selected:
        initial.update(cuenta=selected.pk, monto=selected.saldo)
    form = PagoCuentaForm(request.POST if request.method == "POST" else None,
                          empresa=e, selected=selected, initial=initial)
    if request.method == "POST":
        # Validar el reenvío exacto incluso si la primera solicitud agotó el saldo.
        if key and selected:
            form.fields["cuenta"].queryset = cartera.cuentas(e).filter(pk=selected.pk)
            if request.headers.get("Idempotency-Key"):
                form.fields["operacion"].required = False
        if form.is_valid():
            try:
                order_id = _aplicar(request, e, form.cleaned_data, key)
            except (ValidationError, ObjectDoesNotExist, IdempotencyConflict) as exc:
                error_form(form, exc)
            else:
                messages.success(request, f"Pago registrado · orden #{order_id}. No se ejecutó una transferencia externa.")
                if request.user.has_perm(cartera.VER_ORDEN):
                    return redirect("compras:p2p_recurso_detalle", recurso="pagos", pk=order_id)
                return redirect("core:enterprise_cxp_detail", pk=pk)
    return pagina(request, "registrar_pago", form=form, empresa=e, cuenta=selected,
                  fecha=timezone.localdate(), status_code=400 if form.errors else 200)


def revertir(request, pk):
    permiso(request, cartera.VER_ORDEN, "contabilidad.change_ordenpago")
    e = cartera.empresa_actual(request, cartera.VER_CXP)
    order = get_object_or_404(cartera.ordenes_pago(e), pk=pk)
    reason = request.POST.get("motivo", "").strip()
    if not 5 <= len(reason) <= 200:
        return HttpResponseBadRequest("Documente el motivo de la reversión.")
    try:
        with transaction.atomic():
            order = OrdenPago.objects.select_for_update().get(pk=order.pk, empresa=e)
            if order.estado == "REVERSADA":
                return redirect("compras:p2p_recurso_detalle", recurso="pagos", pk=pk)
            movement = get_object_or_404(
                MovimientoTesoreria.objects.select_for_update(), pk=order.movimiento_tesoreria_id,
                empresa=e, referencia__startswith=f"PAGO_PROVEEDOR:{order.pk}:", tipo="EGRESO",
            )
            app = order.aplicaciones.filter(cuenta_id=order.solicitud.cuenta_id).first()
            if (movement.conciliado or order.estado not in {"PAGADA", "PARCIAL"} or not app
                    or order.aplicaciones.count() != 1 or movement.monto != app.monto):
                raise ValidationError("Revise la conciliación y las aplicaciones de la orden antes de revertir.")
            revertir_pago(context=contexto(request, e, f"revertir-op:{pk}"), orden_id=pk, motivo=reason)
    except (ValidationError, ObjectDoesNotExist) as exc:
        messages.error(request, "; ".join(exc.messages) if isinstance(exc, ValidationError) else "La orden no es reversible.")
    return redirect("compras:p2p_recurso_detalle", recurso="pagos", pk=pk)


class LineaCompraForm(forms.Form):
    detalle_orden_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    cantidad = forms.DecimalField(decimal_places=4, max_digits=14, min_value=Decimal("0.0001"))
    precio = forms.DecimalField(decimal_places=4, max_digits=18, min_value=Decimal("0"))


LineasCompra = forms.formset_factory(LineaCompraForm, extra=0, min_num=1, validate_min=True, can_delete=True)


@require_http_methods(["GET", "POST"])
def registrar_factura(request):
    """Mismo contrato P2P, con filas editables y sin exponer un editor JSON."""
    empresa = cartera.empresa_actual(request, "contabilidad.add_facturaproveedor")
    permiso(request, cartera.VER_FACTURA)
    posted = request.method == "POST"
    data = request.POST if posted else None
    form = FacturaProveedorForm(data, empresa=empresa)
    form.fields.pop("lineas")
    orders = form.fields["orden"].queryset.filter(
        proveedor__empresa=empresa, moneda__empresa=empresa,
    ).select_related("proveedor", "moneda__moneda")
    if (supplier := request.GET.get("proveedor", "")) and not posted:
        if not supplier.isdecimal() or len(supplier) > 15:
            raise Http404
        orders = orders.filter(proveedor_id=supplier)
    form.fields["orden"].queryset = orders
    form.fields["orden"].label_from_instance = lambda x: f"{x.numero} · {x.proveedor.razon_social} · {x.moneda.moneda.codigo}"
    choice = (request.POST if posted else request.GET).get("orden", "")
    order = orders.filter(pk=choice).first() if choice.isascii() and choice.isdigit() and len(choice) < 17 else None
    receipts = form.fields["recepcion"].queryset.filter(orden=order, orden__empresa=empresa)
    form.fields["recepcion"].queryset = receipts
    form.fields["recepcion"].label_from_instance = lambda x: f"{x.numero} · {x.fecha:%d/%m/%Y}"
    form.fields["tasa_cambio"].decimal_places = 6
    form.fields["tasa_cambio"].max_digits = 18
    for name in ("descuentos", "impuesto", "retenciones", "cargos", "anticipos_aplicados"):
        form.fields[name].decimal_places = 2
        form.fields[name].max_digits = 18
    if order:
        form.initial.update(orden=order.pk, tasa_cambio=order.tasa_cambio,
                            recepcion=request.GET.get("recepcion") or receipts.values_list("pk", flat=True).first())
    details = {line.pk: line for line in order.detalles.filter(
        cantidad_recibida__gt=F("cantidad_facturada")
    ).order_by("pk")} if order else {}
    initial = [{"detalle_orden_id": line.pk, "precio": line.precio_unitario,
                "cantidad": line.cantidad_recibida - line.cantidad_facturada} for line in details.values()]
    lines = LineasCompra(data, initial=initial, prefix="items") if order else None
    valid = posted and form.is_valid()
    if posted and not order:
        form.add_error("orden", "Seleccione una orden recibida de esta empresa.")
    if lines:
        lines_ok = posted and lines.is_valid()
        seen = set()
        for item, original in zip(lines.forms, initial):
            item.descripcion = details[original["detalle_orden_id"]].descripcion
        if lines_ok:
            items = []
            for row in lines.forms:
                if row.cleaned_data.get("DELETE"):
                    continue
                line_id = row.cleaned_data.get("detalle_orden_id")
                if line_id not in details or line_id in seen:
                    form.add_error(None, "Hay líneas repetidas o ajenas a la orden.")
                    break
                seen.add(line_id)
                items.append({k: row.cleaned_data[k] for k in ("detalle_orden_id", "cantidad", "precio")})
            if valid and not form.errors and items:
                values = form.cleaned_data
                if values["vence_el"] < values["fecha"]:
                    form.add_error("vence_el", "El vencimiento no puede preceder a la factura.")
                else:
                    try:
                        with transaction.atomic():
                            invoice = crear_factura_proveedor(
                                context=contexto(request, empresa, uuid4()), orden_id=order.pk,
                                recepcion_id=values["recepcion"].pk, datos=values, lineas=items,
                            )
                    except (ObjectDoesNotExist, ValidationError) as exc:
                        error_form(form, exc)
                    else:
                        return redirect("compras:p2p_recurso_detalle", recurso="facturas", pk=invoice.pk)
    return pagina(request, "factura_form", empresa=empresa, form=form, lineas=lines, orden=order, hay_lineas=bool(details),
                  avanzados=[form[k] for k in ("descuentos", "retenciones", "cargos", "anticipos_aplicados")])


def validar_factura(request, pk, accion):
    if accion != "validar":
        raise Http404
    empresa = cartera.empresa_actual(request, cartera.VER_FACTURA)
    permiso(request, "contabilidad.change_facturaproveedor")
    invoice = get_object_or_404(cartera.facturas(empresa), pk=pk)
    if not invoice.orden_id or not OrdenCompraEnterprise.objects.filter(
        empresa=empresa, pk=invoice.orden_id, proveedor=invoice.proveedor, moneda=invoice.moneda
    ).exists() or (invoice.recepcion_id and not RecepcionCompra.objects.filter(
        empresa=empresa, pk=invoice.recepcion_id, orden_id=invoice.orden_id
    ).exists()):
        raise Http404
    try:
        validar_e_integrar_factura(context=contexto(request, empresa, f"validar-factura:{pk}"), factura_id=pk)
    except (ValidationError, ObjectDoesNotExist) as exc:
        messages.error(request, "; ".join(exc.messages) if isinstance(exc, ValidationError) else "La factura ya no es validable.")
    return redirect("compras:p2p_recurso_detalle", recurso="facturas", pk=pk)


def preparar_pago_orden(form, request):
    empresa = cartera.empresa_actual(request, cartera.VER_CXP)
    form.fields["orden"].queryset = cartera.ordenes_pago(empresa).filter(
        estado__in=["APROBADA", "PARCIAL"], solicitud__cuenta__in=pendientes(empresa),
    )
    form.fields["orden"].label_from_instance = lambda x: f"{x.numero} · {x.solicitud.cuenta.factura.numero}"
    form.fields["cuenta_bancaria"].queryset = CuentaBancariaEmpresa.objects.filter(
        empresa=empresa, activa=True, moneda__empresa=empresa, moneda__activa=True,
    )
    form.fields["cuenta_bancaria"].label_from_instance = lambda b: f"{b.banco} · {b.numero_enmascarado}"
    form.fields["caja"].queryset = form.fields["caja"].queryset.filter(
        empresa=empresa, moneda__empresa=empresa, moneda__activa=True,
    )
    if "retencion" in form.fields:
        form.fields["retencion"].help_text = "Dato de la orden. No se descuenta otra vez del egreso."
    if request.GET.get("orden", "").isdigit() and len(request.GET["orden"]) < 16:
        form.initial["orden"] = request.GET["orden"]


@transaction.atomic
def aplicar_orden_existente(request, form, ctx):
    data = form.cleaned_data
    order = get_object_or_404(cartera.ordenes_pago(ctx.empresa).select_for_update(of=("self",)), pk=data["orden"].pk)
    bill = get_object_or_404(pendientes(ctx.empresa).select_for_update(of=("self",)), pk=order.solicitud.cuenta_id)
    source = data.get("cuenta_bancaria") or data.get("caja")
    if not source or source.moneda_id != bill.moneda_id or data["metodo"] == "COMPENSACION":
        raise ValidationError("Use el origen de la misma moneda. La compensación se aplica sin egreso.")
    if order.aplicaciones.exists():
        raise ValidationError("Esta orden ya tiene una aplicación. Registre el saldo por separado desde CxP.")
    type(source).objects.select_for_update().get(pk=source.pk, empresa=ctx.empresa)
    pagar_orden(context=ctx, orden_id=order.pk, cuenta_bancaria=data.get("cuenta_bancaria"),
                caja=data.get("caja"), monto=data["monto"], metodo=data["metodo"],
                referencia=data["referencia"], retencion=data.get("retencion", 0))
    return redirect("compras:p2p_recurso_detalle", recurso="pagos", pk=order.pk)


@require_http_methods(["GET", "POST"])
def pago_multiple(request):
    e = cartera.empresa_actual(request, cartera.VER_CXP)
    form_key = request.POST.get("operacion") or request.headers.get("Idempotency-Key") or ""
    products = pendientes(e)
    banks = CuentaBancariaEmpresa.objects.filter(empresa=e, activa=True, moneda__empresa=e, moneda__activa=True)
    if request.method == "POST":
        try:
            selected = request.POST.getlist("cuentas")
            if (not selected or len(selected) > 100 or not form_key or len(form_key) > 115
                    or any(not i.isascii() or not i.isdigit() or len(i) > 16 for i in selected)):
                raise ValidationError("Seleccione las obligaciones y revise el identificador de operación.")
            money = forms.DecimalField(decimal_places=2, max_digits=18, min_value=Decimal("0.01"))
            expected = money.clean(request.POST.get("monto_total"))
            bank = forms.ModelChoiceField(queryset=banks).clean(request.POST.get("cuenta_bancaria"))
            reference = forms.CharField(max_length=80).clean(request.POST.get("referencia"))
            selected_rows = list(cartera.cuentas(e).filter(pk__in=selected).order_by("pk"))
            if len(selected_rows) != len(selected) or any(x.moneda_id != bank.moneda_id for x in selected_rows):
                raise ValidationError("Revise las obligaciones y la moneda del banco.")
            values = [(x, money.clean(request.POST.get(f"monto_{x.pk}"))) for x in selected_rows]
            if sum(a for _, a in values) > expected:
                raise ValidationError("La suma aplicada no puede superar el monto total.")
            with transaction.atomic():
                record, created = begin(context=contexto(request, e, form_key), operation="compras.pago_multiple",
                    payload={"usuario": request.user.pk, "cuentas": [[x.pk, str(a)] for x, a in values],
                             "banco": bank.pk, "referencia": reference, "total": str(expected)})
                if created:
                    for x, amount in values:
                        _aplicar(request, e, {"cuenta": x, "cuenta_bancaria": bank, "metodo": "TRANSFERENCIA",
                                              "monto": amount, "referencia": reference},
                                 f"multiple:{form_key}:{x.pk}")
                    complete(record, result_reference=values[0][0].pk)
            return redirect("core:enterprise_cxp")
        except (ValidationError, ObjectDoesNotExist, IdempotencyConflict) as exc:
            messages.error(request, "; ".join(exc.messages) if isinstance(exc, ValidationError) else "Revise la selección.")
    return render(request, "core/enterprise/payment_multiple.html",
                  {"empresa": e, "cuentas": products.order_by("pk"), "banks": banks, "operacion": form_key or uuid4()})
