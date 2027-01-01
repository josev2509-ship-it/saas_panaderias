import hashlib
from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from compras.models import Proveedor
from rrhh.access import gestion_humana_requerida
from tesoreria.models import CuentaBancariaEmpresa

from .models import ObligacionPagoNomina, RemesaNomina
from .remesas import destino, remitir, revertir_remesa, terceros


class RemesaForm(forms.Form):
    cuenta = forms.ModelChoiceField(queryset=CuentaBancariaEmpresa.objects.none(), label="Banco de origen")
    referencia = forms.CharField(max_length=80, label="Referencia del egreso bancario")
    monto = forms.DecimalField(max_digits=18, decimal_places=2)
    fecha = forms.DateField(widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    clave = forms.UUIDField(widget=forms.HiddenInput)
    linea = forms.IntegerField(widget=forms.HiddenInput)
    acreedor = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, data, *, obligation, row, banks):
        super().__init__(data, initial={
            "monto": row["pendiente"], "linea": row["linea"].pk, "acreedor": row["acreedor_id"],
            "fecha": timezone.localdate(), "clave": uuid4(),
        }, prefix=str(row["linea"].pk))
        self.fields["cuenta"].queryset = CuentaBancariaEmpresa.objects.filter(
            empresa=obligation.empresa, activa=True, moneda=obligation.moneda,
            pk__in=[int(i) for i in banks if i.isascii() and i.isdigit() and len(i) < 19],
        )
        self.fields["cuenta"].label_from_instance = lambda a: f"{a.banco} · {a.numero_enmascarado}"


@login_required
@require_http_methods(["GET", "POST"])
@gestion_humana_requerida("nomina.view_remesanomina")
@permission_required("nomina.view_remesanomina", raise_exception=True)
def remesas(request, pk):
    from .views import _operation_context, _service_error

    ctx = _operation_context(request)
    o = get_object_or_404(
        ObligacionPagoNomina.objects.filter(
            Q(detalle_nomina__nomina__empresa=ctx.empresa,detalle_nomina__empleado_id=F("empleado_id"))
            | Q(regalia__empresa=ctx.empresa,regalia__empleado_id=F("empleado_id"),
                constancias_fiscales__clase="NAVIDAD", constancias_fiscales__empresa=ctx.empresa)),
        empresa=ctx.empresa, pk=pk, empleado__empresa=ctx.empresa,

        moneda__empresa=ctx.empresa,
    )
    try:
        rows = terceros(o)
    except ValidationError as exc:
        rows = []
        aviso = "; ".join(exc.messages)
    else:
        aviso = ""
    can_register = request.user.has_perms((
        "nomina.registrar_remesa", "nomina.registrar_pago_nomina", "contabilidad.contabilizar_asiento",
    ))
    if request.method == "POST" and not can_register:
        raise PermissionDenied
    selected = request.POST.get("partida") if request.method == "POST" else None
    if request.method == "POST" and selected not in [str(r["linea"].pk) for r in rows]:
        raise Http404
    for row in rows:
        try:
            row["acreedor_id"], banks = destino(ctx, row)
            row["tercero"] = Proveedor.objects.filter(empresa=ctx.empresa, pk=row["acreedor_id"]).first()
            if not row["tercero"]:
                raise ValidationError("Acreedor no habilitado para esta empresa.")
        except ValidationError as exc:
            row["aviso"] = "; ".join(exc.messages)
            if selected == str(row["linea"].pk):
                return _service_error(request, exc, "nomina:remesas", pk=pk)
            continue
        chosen = selected == str(row["linea"].pk)
        if can_register and (chosen or row["pendiente"] > 0):
            form = row["form"] = RemesaForm(request.POST if chosen else None, obligation=o, row=row, banks=banks)
            if chosen and form.is_valid():
                data = form.cleaned_data
                if data["acreedor"] != row["acreedor_id"] or data["linea"] != row["linea"].pk:
                    raise Http404
                try:
                    remitir(context=ctx, obligacion=o, linea=row["linea"], acreedor=row["tercero"],
                            cuenta=data["cuenta"], monto=data["monto"], referencia=data["referencia"],
                            fecha=data["fecha"], clave=data["clave"])
                except ValidationError as exc:
                    form.add_error(None, exc)
                else:
                    return redirect("nomina:remesas", pk=pk)
    return render(request, "nomina/remesas.html", {
        "origen": o, "partidas": rows, "aviso": aviso, "pendiente": sum(r["pendiente"] for r in rows),
        "historial": o.remesas.filter(empresa=ctx.empresa, acreedor__empresa=ctx.empresa,
                                      cuenta__empresa=ctx.empresa).order_by("-fecha", "-pk"),
        "revertir": request.user.has_perms((
            "nomina.revertir_remesa", "nomina.revertir_pago_nomina", "contabilidad.contabilizar_asiento",
        )),
    })


@login_required
@require_POST
@gestion_humana_requerida("nomina.revertir_remesa")
@permission_required("nomina.revertir_remesa", raise_exception=True)
def retorno(request, pk):
    from .views import _operation_context, _service_error

    ctx = _operation_context(request)
    r = get_object_or_404(RemesaNomina, pk=pk, empresa=ctx.empresa, obligacion__empresa=ctx.empresa)
    try:
        revertir_remesa(context=ctx, remesa=r, motivo=request.POST.get("motivo", ""))
    except ValidationError as exc:
        return _service_error(request, exc, "nomina:remesas", pk=r.obligacion_id)
    return redirect("nomina:remesas", pk=r.obligacion_id)


@login_required
@gestion_humana_requerida("nomina.view_remesanomina")
@permission_required("nomina.view_remesanomina", raise_exception=True)
def recibo(request, pk):
    from .views import _e

    company = _e(request)
    r = get_object_or_404(RemesaNomina, pk=pk, empresa=company, obligacion__empresa=company,
                          acreedor__empresa=company, egreso__empresa=company, asiento__empresa=company,
                          linea__asiento__empresa=company, cuenta__empresa=company, obligacion__empleado__empresa=company)
    body = bytes(r.comprobante)
    if (not body or hashlib.sha256(body).hexdigest() != r.sha256
            or r.obligacion.empleado.empresa_id != company.pk or r.linea.cuenta.empresa_id != company.pk):
        raise Http404
    response = HttpResponse(body, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="remesa-{r.pk}.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response
