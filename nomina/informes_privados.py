"""Archivo por versión aprobada. Consultar o imprimir no guarda una nueva versión."""
from hashlib import sha256

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.contrib.auth.decorators import login_required

from documentos.models import Documento
from documentos.services import crear_documento_asociado
from rrhh.access import gestion_humana_requerida

from . import documents
from .models import Nomina, RegaliaPascual

REPORTS = {
    "resumen": (Nomina, documents.payroll_pdf, "detalle", "Resumen consolidado", "nomina.change_nomina"),
    "regalia": (RegaliaPascual, documents.regalia_pdf, "regalia_detalle", "Regalía", "nomina.change_regaliapascual"),
}


def historial_informes(source):
    return Documento.objects.filter(
        content_type=ContentType.objects.get_for_model(source), object_id=source.pk, confidencial=True,
        empresa_id=source.empresa_id, descripcion__startswith="Archivo privado de nómina | SHA256 ",
    ).order_by("-version", "-pk")


def _get_source(request, kind, pk, lock):
    from .views import _e

    model, renderer, route, title, write = REPORTS[kind]
    queryset = model.objects.filter(empresa=_e(request))
    if model is RegaliaPascual:
        queryset = queryset.filter(empleado__empresa=_e(request))
    else:
        queryset = queryset.filter(periodo__empresa=_e(request))
    if lock:
        if not request.user.has_perm(write):
            raise PermissionDenied
        queryset = queryset.select_for_update(of=("self",))
    return get_object_or_404(queryset, pk=pk), renderer, route, title


def _bytes(doc):
    try:
        with doc.archivo.open("rb") as stream:
            raw = stream.read()
    except OSError as exc:
        raise Http404 from exc
    if sha256(raw).hexdigest() != doc.descripcion.rsplit(" ", 1)[-1]:
        raise Http404
    return raw


@transaction.atomic
def _freeze(request, kind, pk):
    item, render_pdf, _, title = _get_source(request, kind, pk, True)
    if item.estado not in ("APROBADA", "CERRADA", "PAGADA", "PENDIENTE_PAGO"):
        raise ValidationError("No se archivan cálculos pendientes de aprobación.")
    previous = historial_informes(item)
    if kind == "resumen" and item.detalles.exclude(empleado__empresa=item.empresa).exists():
        raise Http404
    if not request.user.has_perm("nomina.view_" + item._meta.model_name):
        raise PermissionDenied
    version_posted = request.POST.get("version")
    if version_posted is not None and version_posted != str(previous.count()):
        raise ValidationError("Otra versión se archivó primero. Consulte el historial actualizado.")
    if kind == "regalia":
        from .models import ObligacionPagoNomina
        obligation = ObligacionPagoNomina.objects.select_for_update().filter(
            empresa=item.empresa, regalia=item, empleado=item.empleado,
        ).first()
        if obligation and obligation.estado == "BLOQUEADA":
            raise ValidationError("Revise la obligación antes de archivar.")
    content = render_pdf(item)
    if not content.startswith(b"%PDF-"):
        raise ValidationError("El documento no se generó correctamente.")
    digest = sha256(content).hexdigest()
    caption = f"Archivo privado de nómina | SHA256 {digest}"
    original = previous.filter(descripcion=caption).first()
    if original:
        _bytes(original)
        return original
    version = (previous.values_list("version", flat=True).first() or 0) + 1
    return crear_documento_asociado(
        empresa=item.empresa, objeto=item, usuario=request.user, request=request,
        archivo=ContentFile(content, name=f"{kind}-{pk}-v{version}.pdf"),
        descripcion=caption, titulo=f"{title} #{pk} · {item.estado.replace('_', ' ').title()} · v{version}",
        version=version, fecha_documento=timezone.localdate(), confidencial=True,
    )


def sellar(request, kind, pk):
    from .views import _service_error

    route = REPORTS[kind][2]
    try:
        doc = _freeze(request, kind, pk)
    except ValidationError as exc:
        return _service_error(request, exc, "nomina:" + route, pk=pk)
    return redirect("nomina:" + kind + "_historico", pk=pk, doc=doc.pk)


def abrir(request, kind, pk, doc):
    row, _, _, _ = _get_source(request, kind, pk, False)
    item = get_object_or_404(historial_informes(row), pk=doc)
    response = HttpResponse(_bytes(item), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{kind}-{pk}-v{item.version}.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_nomina")
def archivar_resumen(request, pk):
    return sellar(request, "resumen", pk)


@login_required
@require_POST
@gestion_humana_requerida("nomina.change_regaliapascual")
def archivar_regalia(request, pk):
    return sellar(request, "regalia", pk)


@login_required
@require_GET
@gestion_humana_requerida("nomina.view_nomina")
def resumen(request, pk, doc):
    return abrir(request, "resumen", pk, doc)


@login_required
@require_GET
@gestion_humana_requerida("nomina.view_regaliapascual")
def regalia(request, pk, doc):
    return abrir(request, "regalia", pk, doc)
