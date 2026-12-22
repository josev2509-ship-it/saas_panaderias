from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import (
    AplicacionObligacionNomina,
    AsignacionConceptoEmpleado,
    ObligacionMensualNomina,
)


CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def money(value):
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


def split_monthly(amount, distribution="AMBAS"):
    """Return a deterministic plan; the second portion absorbs the cent."""
    amount = money(amount)
    if amount < ZERO:
        raise ValidationError("La obligación mensual no puede ser negativa.")
    if distribution == "Q1":
        return amount, ZERO
    if distribution == "Q2":
        return ZERO, amount
    if distribution != "AMBAS":
        raise ValidationError("La distribución mensual no está soportada.")
    first = money(amount / Decimal("2"))
    return first, money(amount - first)


def assignment_monthly_amount(assignment, *, monthly_salary, ordinary_monthly=None):
    if assignment.metodo_calculo == "FIJO":
        return money(assignment.importe)
    if assignment.metodo_calculo != "PORCENTAJE":
        raise ValidationError("La asignación requiere una regla de cálculo soportada.")
    bases = {
        "SALARIO_MENSUAL": monthly_salary,
        "ORDINARIO_MENSUAL": ordinary_monthly if ordinary_monthly is not None else monthly_salary,
    }
    if assignment.base_calculo not in bases:
        raise ValidationError("La base porcentual seleccionada requiere una adaptación explícita del motor.")
    return money(Decimal(bases[assignment.base_calculo]) * Decimal(assignment.tasa or 0))


def active_assignments(*, empresa, employee, cycle):
    return AsignacionConceptoEmpleado.objects.filter(
        empresa=empresa,
        empleado=employee,
        activo=True,
        vigente_desde__lte=cycle,
        concepto__activo=True,
        concepto__tipo="DEDUCCION",
        concepto__aplica_ordinaria=True,
    ).filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=cycle)).select_related("concepto").order_by(
        "prioridad", "pk"
    )


@transaction.atomic
def provision_monthly_obligation(
    *, payroll, employee, concept, identity, monthly_amount, distribution="AMBAS",
    assignment=None, snapshot=None,
):
    period = payroll.periodo
    if period.naturaleza != "ORDINARIA":
        return ZERO, None
    periodicity = period.tipo.periodicidad.upper()
    if periodicity not in {"MENSUAL", "QUINCENAL"}:
        raise ValidationError("Las obligaciones mensuales solo están soportadas en nómina mensual o quincenal.")
    cycle = period.ciclo or period.desde.replace(day=1)
    first, second = split_monthly(monthly_amount, distribution)
    obligation, created = ObligacionMensualNomina.objects.select_for_update().get_or_create(
        empresa=payroll.empresa,
        empleado=employee,
        ciclo=cycle,
        identidad=identity,
        defaults={
            "concepto": concept,
            "asignacion": assignment,
            "importe_mensual": money(monthly_amount),
            "programado_q1": first,
            "programado_q2": second,
            "distribucion": distribution,
            "snapshot": snapshot or {},
        },
    )
    applied_total = money(
        obligation.aplicaciones.filter(estado="APLICADA").aggregate(total=Sum("aplicado"))["total"] or ZERO
    )
    if not created:
        if obligation.concepto_id != concept.pk or obligation.asignacion_id != getattr(assignment, "pk", None):
            raise ValidationError("La identidad mensual ya corresponde a otra obligación.")
        if obligation.distribucion != distribution and applied_total:
            obligation.estado = "REVISION"
            obligation.save(update_fields=("estado",))
            raise ValidationError("La distribución cambió después de una aplicación efectiva; requiere revisión.")
        if applied_total > money(monthly_amount):
            obligation.estado = "REVISION"
            obligation.save(update_fields=("estado",))
            raise ValidationError("El nuevo objetivo es menor que lo ya retenido; requiere un ajuste a favor del trabajador.")
        if not applied_total:
            obligation.programado_q1, obligation.programado_q2 = first, second
        elif periodicity == "QUINCENAL" and period.quincena == 2:
            obligation.programado_q2 = money(monthly_amount - applied_total)
        obligation.concepto = concept
        obligation.asignacion = assignment
        obligation.importe_mensual = money(monthly_amount)
        obligation.distribucion = distribution
        obligation.snapshot = snapshot or obligation.snapshot
        obligation.version += 1
        obligation.estado = "PLANIFICADA"
        obligation.save()
    quincena = period.quincena if periodicity == "QUINCENAL" else 1
    scheduled = obligation.programado_q1 if quincena == 1 else obligation.programado_q2
    if periodicity == "MENSUAL":
        scheduled = obligation.importe_mensual
    application = AplicacionObligacionNomina.objects.select_for_update().filter(
        obligacion=obligation, nomina=payroll
    ).first()
    if application and application.estado == "REVERSADA":
        raise ValidationError("La aplicación de esta nómina fue revertida y no se reactiva automáticamente.")
    operation_key = f"NOMINA:{payroll.pk}:OBLIGACION:{obligation.pk}"
    if application:
        if application.estado == "APLICADA" and application.aplicado != money(scheduled):
            raise ValidationError("La retención ya aplicada no puede modificarse al recalcular.")
        if application.estado == "PROVISIONAL":
            application.programado = money(scheduled)
            application.aplicado = money(scheduled)
            application.quincena = quincena
            application.snapshot = snapshot or {}
            application.save(update_fields=("programado", "aplicado", "quincena", "snapshot"))
    else:
        application = AplicacionObligacionNomina.objects.create(
            obligacion=obligation,
            nomina=payroll,
            quincena=quincena,
            programado=money(scheduled),
            aplicado=money(scheduled),
            clave_operacion=operation_key,
            snapshot=snapshot or {},
        )
    return money(scheduled), application


def provision_employee_assignments(*, payroll, employee, monthly_salary):
    if payroll.periodo.naturaleza != "ORDINARIA":
        return ZERO, []
    cycle = payroll.periodo.ciclo or payroll.periodo.desde.replace(day=1)
    total = ZERO
    applications = []
    for assignment in active_assignments(empresa=payroll.empresa, employee=employee, cycle=cycle):
        amount = assignment_monthly_amount(assignment, monthly_salary=monthly_salary)
        scheduled, application = provision_monthly_obligation(
            payroll=payroll,
            employee=employee,
            concept=assignment.concepto,
            assignment=assignment,
            identity=f"ASIGNACION:{assignment.pk}",
            monthly_amount=amount,
            distribution=assignment.distribucion,
            snapshot={
                "asignacion_id": assignment.pk,
                "metodo": assignment.metodo_calculo,
                "base": assignment.base_calculo,
                "tasa": str(assignment.tasa or ""),
                "importe_mensual": str(amount),
                "distribucion": assignment.distribucion,
            },
        )
        total += scheduled
        applications.append(application)
    return money(total), applications


@transaction.atomic
def finalize_payroll_obligations(payroll):
    applications = AplicacionObligacionNomina.objects.select_for_update().filter(
        nomina=payroll, estado="PROVISIONAL"
    ).select_related("obligacion")
    now = timezone.now()
    for application in applications:
        application.estado = "APLICADA"
        application.aplicado_en = now
        application.save(update_fields=("estado", "aplicado_en"))
        obligation = ObligacionMensualNomina.objects.select_for_update().get(pk=application.obligacion_id)
        effective = money(
            obligation.aplicaciones.filter(estado="APLICADA").aggregate(total=Sum("aplicado"))["total"] or ZERO
        )
        if effective == obligation.importe_mensual:
            obligation.estado = "CONCILIADA"
            obligation.save(update_fields=("estado",))


@transaction.atomic
def reverse_payroll_obligations(payroll):
    now = timezone.now()
    for application in AplicacionObligacionNomina.objects.select_for_update().filter(
        nomina=payroll, estado="APLICADA"
    ):
        application.estado = "REVERSADA"
        application.revertido_en = now
        application.save(update_fields=("estado", "revertido_en"))
        ObligacionMensualNomina.objects.filter(pk=application.obligacion_id).update(estado="PLANIFICADA")
