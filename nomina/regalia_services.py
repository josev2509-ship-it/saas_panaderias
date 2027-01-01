from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum

from .models import (
    AcumuladoInicialRegalia,
    DetalleNominaEmpleado,
    FuenteRegaliaPascual,
    RegaliaPascual,
)


CENT = Decimal("0.01")
ZERO = Decimal("0.00")
RULE_VERSION = "REGALIA_ORDINARIA_ANUAL_V1"


def money(value):
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


def _native_sources(*, empresa, employee, year):
    details = DetalleNominaEmpleado.objects.filter(
        nomina__empresa=empresa,
        empleado=employee,
        nomina__periodo__naturaleza="ORDINARIA",
        nomina__periodo__desde__year=year,
        nomina__estado__in=("APROBADA", "CERRADA", "PAGADA"),
    ).select_related("nomina__periodo").prefetch_related("lineas__concepto").order_by(
        "nomina__periodo__desde", "pk"
    )
    sources = []
    for detail in details:
        eligible_additions = sum(
            (
                line.monto
                for line in detail.lineas.all()
                if line.concepto.tipo == "INGRESO"
                and line.concepto.codigo != "SALARIO"
                and line.concepto.acumula_regalia
            ),
            ZERO,
        )
        amount = money(detail.salario_periodo + eligible_additions)
        sources.append({
            "tipo": "NOMINA",
            "clave": f"NOMINA:{detail.pk}",
            "desde": detail.nomina.periodo.desde,
            "hasta": detail.nomina.periodo.hasta,
            "importe": amount,
            "snapshot": {
                "nomina_id": detail.nomina_id,
                "detalle_id": detail.pk,
                "salario_ordinario": str(money(detail.salario_periodo)),
                "otros_ordinarios_elegibles": str(money(eligible_additions)),
            },
        })
    return sources


def _initial_sources(*, empresa, employee, year, native):
    sources = []
    for accumulated in AcumuladoInicialRegalia.objects.filter(
        empresa=empresa, empleado=employee, anio=year
    ).order_by("cobertura_desde", "pk"):
        overlap = any(
            item["desde"] <= accumulated.cobertura_hasta
            and item["hasta"] >= accumulated.cobertura_desde
            for item in native
        )
        if overlap:
            raise ValidationError(
                "El acumulado inicial se solapa con nóminas nativas del mismo devengo; concilie la fuente antes de calcular."
            )
        sources.append({
            "tipo": "ACUMULADO_INICIAL",
            "clave": f"ACUMULADO:{accumulated.pk}",
            "desde": accumulated.cobertura_desde,
            "hasta": accumulated.cobertura_hasta,
            "importe": money(accumulated.importe_elegible),
            "snapshot": {
                "acumulado_id": accumulated.pk,
                "descripcion": accumulated.descripcion_fuente,
                "soporte": bool(accumulated.soporte),
            },
        })
    return sources


def _december_projection(*, employee, year, sources):
    december_start, december_end = date(year, 12, 1), date(year, 12, 31)
    if any(item["desde"] <= december_end and item["hasta"] >= december_start for item in sources):
        return None
    if employee.fecha_ingreso > december_end:
        return None
    return {
        "tipo": "PROYECCION",
        "clave": f"PROYECCION:DICIEMBRE:{year}",
        "desde": december_start,
        "hasta": december_end,
        "importe": money(employee.salario),
        "snapshot": {
            "supuesto": "Salario mensual contractual vigente; pendiente confirmar devengo de diciembre.",
            "salario_maestro": str(money(employee.salario)),
        },
    }


@transaction.atomic
def calculate_regalia(*, empresa, employee, year, improvement=ZERO, project_december=False):
    if employee.empresa_id != empresa.pk:
        raise ValidationError("El empleado pertenece a otra empresa.")
    if year < 2000 or year > 2100:
        raise ValidationError("El ejercicio de regalía no es válido.")
    native = _native_sources(empresa=empresa, employee=employee, year=year)
    initial = _initial_sources(empresa=empresa, employee=employee, year=year, native=native)
    sources = native + initial
    projection = _december_projection(employee=employee, year=year, sources=sources) if project_december else None
    if projection:
        sources.append(projection)
    devengada = money(sum((item["importe"] for item in native), ZERO))
    inicial = money(sum((item["importe"] for item in initial), ZERO))
    proyectada = money(projection["importe"] if projection else ZERO)
    total = money(devengada + inicial + proyectada)
    twelfth = money(total / Decimal("12"))
    improvement = money(improvement)
    recognized = money(twelfth + improvement)
    regalia, created = RegaliaPascual.objects.select_for_update().get_or_create(
        empresa=empresa,
        empleado=employee,
        anio=year,
        defaults={"monto": recognized},
    )
    if not created and regalia.estado != "CALCULADA":
        current = (regalia.total_base, regalia.total_reconocido)
        proposed = (total, recognized)
        if current != proposed:
            raise ValidationError("La regalía aprobada no se recalcula ni reescribe; registre un ajuste respaldado.")
        return regalia
    regalia.monto = recognized
    regalia.base_devengada = devengada
    regalia.base_inicial = inicial
    regalia.base_proyectada = proyectada
    regalia.total_base = total
    regalia.duodecima = twelfth
    regalia.mejora_acordada = improvement
    regalia.total_reconocido = recognized
    regalia.cobertura_desde = min((item["desde"] for item in sources), default=None)
    regalia.cobertura_hasta = max((item["hasta"] for item in sources), default=None)
    regalia.regla_version = RULE_VERSION
    regalia.requiere_revision = bool(projection)
    regalia.motivo_revision = "La proyección de diciembre debe conciliarse con el devengo definitivo." if projection else ""
    regalia.snapshot = {
        "regla": RULE_VERSION,
        "fuentes": len(sources),
        "base_devengada": str(devengada),
        "base_inicial": str(inicial),
        "base_proyectada": str(proyectada),
        "duodecima_laboral": str(twelfth),
        "mejora_separada": str(improvement),
        "parte_fiscal_exenta_reconocida": str(twelfth),
        "tratamiento_mejora": "Requiere tratamiento fiscal documentado" if improvement else "No aplica",
    }
    regalia.save()
    regalia.fuentes_detalle.all().delete()
    FuenteRegaliaPascual.objects.bulk_create([
        FuenteRegaliaPascual(
            regalia=regalia,
            tipo=item["tipo"],
            clave_fuente=item["clave"],
            cobertura_desde=item["desde"],
            cobertura_hasta=item["hasta"],
            importe_elegible=item["importe"],
            snapshot=item["snapshot"],
        )
        for item in sources
    ])
    return regalia
