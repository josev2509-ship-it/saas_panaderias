"""Captura de notas tradicionales, con o sin NCF, exclusivamente en la emisión local. Nunca en una descarga."""
import hashlib
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone


@transaction.atomic
def archivar_original(*, nota, empresa, tipo):
    # La representación aprobada sigue en el módulo de notas. Importación tardía:
    # los servicios pueden inicializarse sin resolver plantillas ni depender de URLs.
    from comercial.note_views import _render_pdf

    if (tipo not in {"credito", "debito"} or nota.empresa_id != empresa.pk
            or nota.factura.empresa_id != empresa.pk or nota.estado != "EMITIDA"
            or (nota.ncf and not nota.ncf.startswith("B04" if tipo == "credito" else "B03"))
            or nota.factura.ncf.upper().startswith("E")):
        raise ValidationError("La nota no dispone de un original tradicional autorizado.")
    if nota.pdf_original or nota.pdf_hash or nota.pdf_generado_en or nota.pdf_plantilla_version:
        raise ValidationError("No se permite sustituir el PDF histórico.")

    contenido = _render_pdf(nota, empresa, tipo)
    nombre = f"{empresa.pk}/{tipo}/{nota.numero}.pdf"
    # Fallar dentro de la transacción de emisión si el backend no conserva los bytes.
    try:
        nota.pdf_original.save(nombre, ContentFile(contenido), save=False)
    except OSError as exc:
        raise ValidationError("No se pudo conservar el original; emisión cancelada.") from exc
    nota.pdf_hash = hashlib.sha256(contenido).hexdigest()
    with nota.pdf_original.open("rb") as original:
        if hashlib.sha256(original.read()).hexdigest() != nota.pdf_hash:
            raise ValidationError("No se pudo verificar la copia privada de la nota.")
    nota.pdf_generado_en = timezone.now()
    nota.pdf_plantilla_version = "notas-tradicionales-v1"
    nota.save(update_fields=["pdf_original", "pdf_hash", "pdf_generado_en", "pdf_plantilla_version", "actualizado_en"])
