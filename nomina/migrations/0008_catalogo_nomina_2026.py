from datetime import date
from decimal import Decimal

from django.db import migrations
from django.db.models import Max


ISR_2026 = [
    {"desde": "0.00", "hasta": "416220.00", "fijo": "0.00", "tasa": "0.00", "excedente": "0.00"},
    {"desde": "416220.01", "hasta": "624329.00", "fijo": "0.00", "tasa": "0.15", "excedente": "416220.01"},
    {"desde": "624329.01", "hasta": "867123.00", "fijo": "31216.00", "tasa": "0.20", "excedente": "624329.01"},
    {"desde": "867123.01", "hasta": None, "fijo": "79776.00", "tasa": "0.25", "excedente": "867123.01"},
]

SOURCES = [
    "https://www.tss.gob.do/preguntas-frecuentes/",
    "https://tss.gob.do/assets/reso01-2025.pdf",
    "https://www.dgii.gov.do/legislacion/resoluciones/Documents/DDG-%20AR1-2026-00001.pdf",
]


def seed_catalog(apps, schema_editor):
    Empresa = apps.get_model("conduces", "Empresa")
    Parametro = apps.get_model("nomina", "ParametroLegalNomina")
    Concepto = apps.get_model("nomina", "ConceptoNomina")
    periods = (
        ("RD Nómina 2026 · enero", date(2026, 1, 1), date(2026, 1, 31), "216748.00", "433496.00", "86699.20", "TSS PRIMERO/TERCERO; DGII QUINTO"),
        ("RD Nómina 2026 · desde febrero", date(2026, 2, 1), date(2026, 12, 31), "232230.00", "464460.00", "92892.00", "TSS SEGUNDO/TERCERO; DGII QUINTO"),
    )
    for empresa in Empresa.objects.iterator():
        for name, start, end, sfs_cap, svds_cap, srl_cap, article in periods:
            if Parametro.objects.filter(empresa_id=empresa.pk, vigente_desde=start).exists():
                continue
            version = (Parametro.objects.filter(empresa_id=empresa.pk).aggregate(value=Max("version"))["value"] or 0) + 1
            Parametro.objects.create(
                empresa_id=empresa.pk,
                nombre=name,
                version=version,
                vigente_desde=start,
                vigente_hasta=end,
                sfs_empleado=Decimal("0.0304"),
                afp_empleado=Decimal("0.0287"),
                sfs_empleador=Decimal("0.0709"),
                svds_empleador=Decimal("0.0710"),
                srl_fijo=Decimal("0.0100"),
                srl_variable=Decimal("0"),
                infotep_empleador=Decimal("0.0100"),
                tope_sfs=Decimal(sfs_cap),
                tope_svds=Decimal(svds_cap),
                tope_srl=Decimal(srl_cap),
                escala_isr=ISR_2026,
                fuentes=SOURCES,
                procedencia="OFICIAL",
                estado_verificacion="VERIFICADO",
                instrumento="Resolución TSS 01-2025 y DDG-AR1-2026-00001",
                articulo=article,
                fuente_url=SOURCES[1],
                extraccion_version="CATALOGO_RD_2026_V1",
                activo=True,
            )
        Concepto.objects.filter(empresa_id=empresa.pk, codigo="SALARIO").update(acumula_regalia=True)


class Migration(migrations.Migration):

    dependencies = [("nomina", "0007_acumuladoinicialregalia_aplicacionobligacionnomina_and_more")]

    operations = [migrations.RunPython(seed_catalog, migrations.RunPython.noop)]
