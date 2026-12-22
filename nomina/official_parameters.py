import hashlib
import json
import re
import socket
from datetime import date, timedelta
from decimal import Decimal
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import ConsultaParametroOficial, ParametroLegalNomina, PropuestaParametroOficial
from .parameter_catalog import content_hash, ensure_offline_catalog, normalize_value, normalized_parameter_payload


TSS_URL = "https://www.tss.gob.do/preguntas-frecuentes/"
DGII_URL = "https://www.dgii.gov.do/cicloContribuyente/obligacionesTributarias/principalesImpuestos/Paginas/impuestoSobreRenta.aspx"
ALLOWED_HOSTS = {"tss.gob.do", "www.tss.gob.do", "dgii.gov.do", "www.dgii.gov.do"}
MAX_SOURCE_BYTES = 2_000_000


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())


def _plain_text(content):
    parser = _TextExtractor()
    parser.feed(content.decode("utf-8", errors="replace"))
    return " ".join(parser.parts).replace("\xa0", " ")


def fetch_official_url(url, *, timeout=12):
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValidationError("La fuente no pertenece a un origen institucional permitido.")
    request = Request(url, headers={"User-Agent": "SASTRE-ERP-Parametros/1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            final = urlparse(response.geturl())
            if final.scheme != "https" or final.hostname not in ALLOWED_HOSTS:
                raise ValidationError("La fuente redirigió fuera de los orígenes institucionales permitidos.")
            content = response.read(MAX_SOURCE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, socket.timeout) as exc:
        raise ValidationError(f"No se pudo consultar la fuente institucional: {exc.__class__.__name__}.") from exc
    if len(content) > MAX_SOURCE_BYTES:
        raise ValidationError("La respuesta institucional excede el límite permitido.")
    return content


def _find_decimal(text, pattern, label):
    match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
    if not match:
        raise ValidationError(f"La fuente no contiene un valor verificable para {label}.")
    return match.group(1).replace(",", "").rstrip(".,")


def _rate(value):
    return f"{(Decimal(value) / Decimal('100')):.4f}"


def parse_tss(content):
    text = _plain_text(content)
    required = ("Seguro Familiar de Salud", "Seguro de Vejez", "Seguro de Riesgo")
    if any(value.lower() not in text.lower() for value in required):
        raise ValidationError("El formato TSS no contiene la tabla completa esperada.")
    rates = re.search(
        r"Trabajador\s+([0-9.]+)%\s+([0-9.]+)%.*?Empleador\s+([0-9.]+)%\s+([0-9.]+)%\s+([0-9.]+)%\s+cuota fija.*?([0-9.]+)\s*-\s*([0-9.]+)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if not rates:
        raise ValidationError("La fuente TSS no contiene la matriz completa de tasas trabajador/empleador.")
    payload = {
        "sfs_empleado": _rate(rates.group(1)),
        "afp_empleado": _rate(rates.group(2)),
        "sfs_empleador": _rate(rates.group(3)),
        "svds_empleador": _rate(rates.group(4)),
        "srl_fijo": _rate(rates.group(5)),
        "tope_srl": _find_decimal(text, r"Riesgo(?:s)? Laboral.{0,180}?RD\$?\s*([0-9][0-9,.]+)", "tope SRL"),
        "tope_sfs": _find_decimal(text, r"Seguro Familiar de Salud.{0,180}?RD\$?\s*([0-9][0-9,.]+)", "tope SFS"),
        "tope_svds": _find_decimal(text, r"Vejez, Discapacidad y Sobrevivencia.{0,180}?RD\$?\s*([0-9][0-9,.]+)", "tope SVDS"),
        "srl_variable_range": [_rate(rates.group(6)), _rate(rates.group(7))],
    }
    expected = {"tope_srl": "92892.00", "tope_sfs": "232230.00", "tope_svds": "464460.00"}
    if any(payload[key] != value for key, value in expected.items()):
        raise ValidationError("Los topes TSS recuperados no forman una tabla 2026 reconocida; requieren revisión manual.")
    return {
        "fuente": "TSS",
        "documento": "Preguntas frecuentes TSS · porcentajes y topes",
        "fuente_url": TSS_URL,
        "vigente_desde": date(2026, 2, 1),
        "payload": payload,
        "evidencia_hash": hashlib.sha256(content).hexdigest(),
    }


def parse_dgii(content):
    text = _plain_text(content)
    table = re.search(
        r"Escala retención asalariados\s+(\d{4}).*?Rentas hasta RD\$([0-9,.]+).*?"
        r"Rentas desde RD\$([0-9,.]+) hasta RD\$([0-9,.]+).*?([0-9]+)% del excedente de RD\$([0-9,.]+).*?"
        r"Rentas desde RD\$([0-9,.]+) hasta RD\$([0-9,.]+).*?RD\$([0-9,.]+) más el ([0-9]+)% del excedente de RD\$([0-9,.]+).*?"
        r"Rentas desde\s+RD\$([0-9,.]+) en adelante.*?RD\$([0-9,.]+) más el ([0-9]+)% del excedente de RD\$([0-9,.]+)",
        text.replace("\u200b", ""),
        re.IGNORECASE | re.DOTALL,
    )
    if not table or table.group(1) != "2026":
        raise ValidationError("La fuente DGII no contiene la escala completa 2026 reconocida.")
    values = [value.replace(",", "").rstrip(".,") for value in table.groups()[1:]]
    exempt_page, start_15, end_15, rate_15, excess_15, start_20, end_20, fixed_20, rate_20, excess_20, start_25, fixed_25, rate_25, excess_25 = values
    if (start_15, excess_15, start_20, excess_20, end_20, start_25, excess_25) != (
        "416220.01", "416220.01", "624329.01", "624329.01", "867123.00", "867123.01", "867123.01"
    ):
        raise ValidationError("La escala DGII cambió de estructura o límites y requiere revisión del motor.")
    known_endpoint_discrepancy = (exempt_page, end_15) == ("416220.01", "624329.01")
    if not known_endpoint_discrepancy:
        raise ValidationError(
            "Los límites superiores publicados por DGII no coinciden con la evidencia HTML conocida; "
            "requieren revisión manual."
        )
    scale = [
        {"desde": "0.00", "hasta": str(Decimal(start_15) - Decimal("0.01")), "fijo": "0.00", "tasa": "0.00", "excedente": "0.00"},
        {"desde": start_15, "hasta": str(Decimal(start_20) - Decimal("0.01")), "fijo": "0.00", "tasa": str(Decimal(rate_15) / 100), "excedente": excess_15},
        {"desde": start_20, "hasta": end_20, "fijo": fixed_20, "tasa": str(Decimal(rate_20) / 100), "excedente": excess_20},
        {"desde": start_25, "hasta": None, "fijo": fixed_25, "tasa": str(Decimal(rate_25) / 100), "excedente": excess_25},
    ]
    return {
        "fuente": "DGII",
        "documento": "Escala retención asalariados 2026",
        "fuente_url": DGII_URL,
        "vigente_desde": date(2026, 1, 1),
        "payload": {"escala_isr": scale},
        "evidencia_hash": hashlib.sha256(content).hexdigest(),
        "requiere_revision": True,
        "mensaje_revision": (
            "La página HTML muestra .01 como límite superior, mientras el catálogo oficial "
            "normalizado usa .00 para evitar solapamiento. Se conserva la evidencia y no se "
            "adopta automáticamente."
        ),
    }


def _proposal_state(current, payload):
    current_payload = normalized_parameter_payload(current)
    compared = {key: current_payload.get(key) for key in payload if key in current_payload}
    comparable_payload = {key: normalize_value(value) for key, value in payload.items() if key in current_payload}
    return "SIN_CAMBIOS" if compared == comparable_payload else "PENDIENTE"


@transaction.atomic
def search_official_updates(*, empresa, usuario, fetcher=fetch_official_url):
    ensure_offline_catalog(empresa)
    current = ParametroLegalNomina.objects.filter(empresa=empresa, activo=True, vigente_desde__lte=timezone.localdate()).order_by("-vigente_desde", "-version").first()
    consultation = ConsultaParametroOficial.objects.create(
        empresa=empresa, iniciada_por=usuario, version_base=current.version if current else None,
    )
    errors = {}
    created = []
    for source, url, parser in (("TSS", TSS_URL, parse_tss), ("DGII", DGII_URL, parse_dgii)):
        try:
            result = parser(fetcher(url))
            payload_hash = content_hash(result["payload"])
            proposal = PropuestaParametroOficial.objects.create(
                consulta=consultation,
                fuente=result["fuente"],
                documento=result["documento"],
                fuente_url=result["fuente_url"],
                vigente_desde=result["vigente_desde"],
                payload=result["payload"],
                contenido_hash=payload_hash,
                evidencia_hash=result["evidencia_hash"],
                estado=(
                    "CONFLICTO" if result.get("requiere_revision") else
                    _proposal_state(current, result["payload"]) if current else "PENDIENTE"
                ),
                mensaje=result.get("mensaje_revision", ""),
            )
            created.append(proposal)
        except ValidationError as exc:
            errors[source] = "; ".join(exc.messages)
    consultation.estado = "ERROR" if not created else "PARCIAL" if errors else "OK"
    consultation.completada_en = timezone.now()
    consultation.mensaje = "Consulta institucional completada." if not errors else "Una o más fuentes requieren revisión."
    consultation.resumen = {"fuentes_ok": [item.fuente for item in created], "errores": errors}
    consultation.save(update_fields=("estado", "completada_en", "mensaje", "resumen"))
    return consultation


@transaction.atomic
def apply_official_update(*, empresa, consultation, usuario):
    consultation = ConsultaParametroOficial.objects.select_for_update().get(pk=consultation.pk, empresa=empresa)
    if consultation.estado == "APLICADA":
        applied = consultation.propuestas.exclude(parametro_aplicado=None).first()
        return applied.parametro_aplicado if applied else None
    current = ParametroLegalNomina.objects.select_for_update().filter(
        empresa=empresa, activo=True, vigente_desde__lte=timezone.localdate()
    ).order_by("-vigente_desde", "-version").first()
    if not current or current.version != consultation.version_base:
        raise ValidationError("La versión vigente cambió desde la comparación; consulte nuevamente.")
    proposals = list(consultation.propuestas.select_for_update().filter(estado="PENDIENTE"))
    if not proposals:
        raise ValidationError("La consulta no contiene cambios pendientes de aplicación.")
    if current.procedencia == "MANUAL":
        for item in proposals:
            item.estado = "CONFLICTO"
            item.mensaje = "La versión vigente es manual; requiere comparación y adopción explícita."
            item.save(update_fields=("estado", "mensaje"))
        raise ValidationError("La configuración manual vigente no se sustituye automáticamente.")
    payload = normalized_parameter_payload(current)
    evidence = []
    effective = max(item.vigente_desde for item in proposals)
    for item in proposals:
        payload.update({key: value for key, value in item.payload.items() if key in payload})
        evidence.append({"fuente": item.fuente, "documento": item.documento, "url": item.fuente_url, "hash": item.evidencia_hash})
    normalized_hash = content_hash(payload)
    existing = ParametroLegalNomina.objects.filter(empresa=empresa, contenido_hash=normalized_hash, vigente_desde=effective).first()
    if existing:
        parameter = existing
    else:
        if current.vigente_desde < effective and (
            current.vigente_hasta is None or current.vigente_hasta >= effective
        ):
            current.vigente_hasta = effective - timedelta(days=1)
            current.save(update_fields=("vigente_hasta",))
        version = (ParametroLegalNomina.objects.filter(empresa=empresa).aggregate(value=Max("version"))["value"] or 0) + 1
        parameter = ParametroLegalNomina.objects.create(
            empresa=empresa,
            nombre=f"Actualización oficial {effective:%m/%Y}",
            version=version,
            vigente_desde=effective,
            vigente_hasta=date(effective.year, 12, 31),
            fuentes=evidence,
            procedencia="OFICIAL",
            estado_verificacion="VERIFICADO",
            instrumento="Consulta institucional TSS/DGII",
            fuente_url=proposals[0].fuente_url,
            consultado_en=consultation.completada_en,
            evidencia_hash=content_hash(evidence),
            extraccion_version="OFICIAL_HTML_V1",
            responsable=usuario,
            contenido_hash=normalized_hash,
            adoptado_en=timezone.now(),
            activo=True,
            **payload,
        )
    for item in proposals:
        item.estado = "APLICADA"
        item.parametro_aplicado = parameter
        item.save(update_fields=("estado", "parametro_aplicado"))
    consultation.estado = "APLICADA"
    consultation.save(update_fields=("estado",))
    parameter.refresh_from_db()
    return parameter
