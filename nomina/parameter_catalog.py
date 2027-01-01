import hashlib
import json
from datetime import date
from decimal import Decimal

from django.db.models import Max
from .models import ParametroLegalNomina


ISR_2026 = [
    {"desde": "0.00", "hasta": "416220.00", "fijo": "0.00", "tasa": "0.00", "excedente": "0.00"},
    {"desde": "416220.01", "hasta": "624329.00", "fijo": "0.00", "tasa": "0.15", "excedente": "416220.01"},
    {"desde": "624329.01", "hasta": "867123.00", "fijo": "31216.00", "tasa": "0.20", "excedente": "624329.01"},
    {"desde": "867123.01", "hasta": None, "fijo": "79776.00", "tasa": "0.25", "excedente": "867123.01"},
]

OFFICIAL_SOURCES_2026 = [
    "https://www.tss.gob.do/preguntas-frecuentes/",
    "https://tss.gob.do/assets/reso01-2025.pdf",
    "https://www.dgii.gov.do/legislacion/resoluciones/Documents/DDG-%20AR1-2026-00001.pdf",
]

CATALOG_2026 = (
    {
        "nombre": "RD Nómina 2026 · enero",
        "vigente_desde": date(2026, 1, 1),
        "vigente_hasta": date(2026, 1, 31),
        "sfs_empleado": Decimal("0.0304"),
        "afp_empleado": Decimal("0.0287"),
        "sfs_empleador": Decimal("0.0709"),
        "svds_empleador": Decimal("0.0710"),
        "srl_fijo": Decimal("0.0100"),
        "srl_variable": Decimal("0.0000"),
        "infotep_empleador": Decimal("0.0100"),
        "tope_sfs": Decimal("216748.00"),
        "tope_svds": Decimal("433496.00"),
        "tope_srl": Decimal("86699.20"),
        "escala_isr": ISR_2026,
        "instrumento": "Resolución TSS 01-2025 y DDG-AR1-2026-00001",
        "articulo": "TSS PRIMERO/TERCERO; DGII QUINTO",
        "fuente_url": OFFICIAL_SOURCES_2026[1],
        # La fecha de publicación no se infiere: TSS y DGII son instrumentos
        # distintos y el catálogo conserva sus referencias por separado.
        "publicado_en": None,
    },
    {
        "nombre": "RD Nómina 2026 · desde febrero",
        "vigente_desde": date(2026, 2, 1),
        "vigente_hasta": date(2026, 12, 31),
        "sfs_empleado": Decimal("0.0304"),
        "afp_empleado": Decimal("0.0287"),
        "sfs_empleador": Decimal("0.0709"),
        "svds_empleador": Decimal("0.0710"),
        "srl_fijo": Decimal("0.0100"),
        "srl_variable": Decimal("0.0000"),
        "infotep_empleador": Decimal("0.0100"),
        "tope_sfs": Decimal("232230.00"),
        "tope_svds": Decimal("464460.00"),
        "tope_srl": Decimal("92892.00"),
        "escala_isr": ISR_2026,
        "instrumento": "Resolución TSS 01-2025 y DDG-AR1-2026-00001",
        "articulo": "TSS SEGUNDO/TERCERO; DGII QUINTO",
        "fuente_url": OFFICIAL_SOURCES_2026[1],
        "publicado_en": None,
    },
)


def normalize_value(value):
    if isinstance(value, dict):
        return {key: normalize_value(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [normalize_value(item) for item in value]
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, str):
        try:
            return format(Decimal(value).normalize(), "f")
        except Exception:
            return value
    return value


def normalized_parameter_payload(data):
    keys = (
        "sfs_empleado", "afp_empleado", "sfs_empleador", "svds_empleador",
        "srl_fijo", "srl_variable", "infotep_empleador", "tope_sfs",
        "tope_svds", "tope_srl", "escala_isr",
    )
    payload = {}
    for key in keys:
        value = data[key] if isinstance(data, dict) else getattr(data, key)
        payload[key] = normalize_value(value)
    return payload


def content_hash(payload):
    serialized = json.dumps(normalize_value(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def ensure_offline_catalog(empresa):
    created = []
    for item in CATALOG_2026:
        if ParametroLegalNomina.objects.filter(empresa=empresa, vigente_desde=item["vigente_desde"]).exists():
            continue
        version = (ParametroLegalNomina.objects.filter(empresa=empresa).aggregate(value=Max("version"))["value"] or 0) + 1
        payload = normalized_parameter_payload(item)
        created.append(ParametroLegalNomina.objects.create(
            empresa=empresa,
            version=version,
            fuentes=OFFICIAL_SOURCES_2026,
            procedencia="OFICIAL",
            estado_verificacion="VERIFICADO",
            # Un hash de identidad del catálogo no se presenta como hash del
            # documento oficial descargado. Ese dato solo se llena al hacer
            # una consulta institucional real.
            evidencia_hash="",
            extraccion_version="CATALOGO_RD_2026_V1",
            contenido_hash=content_hash(payload),
            activo=True,
            **item,
        ))
    return created
