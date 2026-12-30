"""Bases especiales fuera de las reglas de conversión de salario."""
from decimal import Decimal

from django.core.exceptions import ValidationError

from .models import ConceptoNomina
from .payroll_engine import money


def riesgo(empresa, periodo, legal):
    if legal.empresa_id != empresa.pk or not legal.vigente_desde <= periodo.hasta <= (legal.vigente_hasta or periodo.hasta):
        raise ValidationError("Fuera de vigencia de la tarifa.")
    if legal.srl_variable and not (legal.instrumento.strip() and legal.fuentes):
        raise ValidationError("Falta fuente de la clase de riesgo.")
    return legal.srl_fijo + legal.srl_variable, {
        "fijo": str(legal.srl_fijo), "variable": str(legal.srl_variable),
        "tope": str(legal.tope_srl), "instrumento": legal.instrumento, "estado": legal.estado_verificacion,
        "advertencia": "" if legal.srl_variable else "Sin componente variable en catálogo. Verificar clasificación con la TSS.",
    }


def participacion(empresa, empleado, periodo, novedades):
    """Solo participación en beneficios documentada; no todo bono es distribución de utilidades."""
    monto = Decimal(0)
    for n in novedades:
        c = n.concepto
        if c.codigo != "UTILIDADES_ART24":
            continue
        if (c.empresa_id != empresa.pk or n.empresa_id != empresa.pk or n.empleado_id != empleado.pk
                or n.periodo_id != periodo.pk or c.tipo != "INGRESO" or not c.activo or not c.gravable
                or c.cotiza_tss or c.cotiza_infotep or c.acumula_regalia or n.monto<=0
                or periodo.naturaleza!="ORDINARIA" or periodo.tipo.periodicidad not in ("MENSUAL","QUINCENAL")):
            raise ValidationError("Revise la clasificación documentada de beneficios y su período ordinario.")
        monto += n.monto
    return money(monto), money(monto * Decimal("0.005"))


def aporte_personal(empresa):
    obj,_ = ConceptoNomina.objects.get_or_create(empresa=empresa, codigo="INFOTEP_BENEF",
        defaults={"tipo":"DEDUCCION","nombre":"INFOTEP · participación en beneficios","origen":"LEGAL"})
    if obj.tipo!="DEDUCCION" or not obj.activo:
        raise ValidationError("No hay concepto válido para la contribución personal.")
    return obj
