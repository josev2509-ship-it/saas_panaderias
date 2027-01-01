from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from rrhh.models import AusenciaEmpleado, ContratoEmpleado, Empleado, HoraExtra, LicenciaEmpleado, SalidaEmpleado

from .deduction_services import provision_employee_assignments, provision_monthly_obligation
from .loan_services import provision_payroll_loans
from .models import (
    ConceptoNomina,
    CuotaPrestamoEmpleado,
    DetalleNominaEmpleado,
    IncidenciaCalculoNomina,
    LineaDetalleNomina,
    Nomina,
    NovedadNomina,
    ParametroLegalNomina,
    ReferenciaSalarioCiclo,
)
from .parameter_catalog import ensure_offline_catalog
from .payroll_calendar import (
    REPARTO_MENSUAL_QUINCENAL_VERSION,
    detalles_quincenales_del_ciclo,
    empleados_elegibles_periodo,
    nominas_ordinarias_solapadas,
    validar_configuracion_periodo,
)

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
DEFAULT_ISR_2026 = [
    {"desde": "0", "hasta": "416220.00", "fijo": "0", "tasa": "0", "excedente": "0"},
    {"desde": "416220.00", "hasta": "624329.00", "fijo": "0", "tasa": "0.15", "excedente": "416220.00"},
    {"desde": "624329.00", "hasta": "867123.00", "fijo": "31216.00", "tasa": "0.20", "excedente": "624329.00"},
    {"desde": "867123.00", "hasta": None, "fijo": "79776.00", "tasa": "0.25", "excedente": "867123.00"},
]
OFFICIAL_SOURCES = [
    "https://tss.gob.do/tss-informa-nuevos-topes-de-cotizacion-del-regimen-contributivo-del-sdss/",
    "https://www.tss.gob.do/assets/guiausuario24b.pdf",
    "https://ayuda.dgii.gov.do/conversations/impuesto-sobre-la-renta-isr/ca687-cul-es-la-escala-salarial-correspondiente-al-ao-2026-del-impuesto-sobre-la-renta-isr/696a664277932619036537b8",
]


def money(value):
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


def ensure_legal_parameters(empresa, fecha=None):
    fecha = fecha or timezone.localdate()
    current = ParametroLegalNomina.objects.filter(empresa=empresa, activo=True, vigente_desde__lte=fecha).filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=fecha)).first()
    if current:
        return current
    ensure_offline_catalog(empresa)
    current = ParametroLegalNomina.objects.filter(empresa=empresa, activo=True, vigente_desde__lte=fecha).filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=fecha)).first()
    if current:
        return current
    if fecha.year != 2026:
        raise ValidationError("No existe una parametrización legal versionada para la fecha del período.")
    raise ValidationError("No existe una parametrización legal versionada para la fecha del período.")


def parameter_snapshot(p):
    keys = ("sfs_empleado", "afp_empleado", "sfs_empleador", "svds_empleador", "srl_fijo", "srl_variable", "infotep_empleador", "tope_sfs", "tope_svds", "tope_srl")
    data = {key: str(getattr(p, key)) for key in keys}
    data.update({"id": p.pk, "version": p.version, "vigente_desde": p.vigente_desde.isoformat(), "escala_isr": p.escala_isr, "fuentes": p.fuentes})
    return data


def calculate_isr_annual(taxable_annual, brackets):
    taxable_annual = Decimal(taxable_annual)
    for bracket in brackets:
        start = Decimal(bracket["desde"])
        end = Decimal(bracket["hasta"]) if bracket.get("hasta") else None
        if taxable_annual >= start and (end is None or taxable_annual <= end):
            return money(Decimal(bracket["fijo"]) + max(taxable_annual - Decimal(bracket["excedente"]), ZERO) * Decimal(bracket["tasa"]))
    return ZERO


PERIODOS_POR_MES = {"MENSUAL": Decimal("1"), "QUINCENAL": Decimal("2"), "SEMANAL": Decimal("4")}


def salario_ordinario_periodo(empleado, periodo, *, salario_referencia=None):
    """Convierte la base canónica sin saltarse el motor legal de TSS/ISR."""
    origen = (empleado.frecuencia_salario or "MENSUAL").upper()
    destino = periodo.tipo.periodicidad.upper()
    if origen == "ESPECIAL" or destino == "ESPECIAL":
        if origen != destino:
            raise ValidationError(f"La frecuencia salarial especial de {empleado.codigo} requiere un valor explícito para este período.")
        return money(empleado.salario)
    if origen not in PERIODOS_POR_MES or destino not in PERIODOS_POR_MES:
        raise ValidationError(f"Frecuencia salarial no soportada para {empleado.codigo}.")
    if origen == "MENSUAL" and destino == "QUINCENAL":
        validar_configuracion_periodo(periodo)
        if (empleado.frecuencia_pago or "").upper() != "QUINCENAL":
            raise ValidationError(
                f"{empleado.codigo} tiene salario mensual, pero su frecuencia de pago no es quincenal."
            )
        mensual = money(salario_referencia if salario_referencia is not None else empleado.salario)
        primera = money(mensual / Decimal("2"))
        return primera if periodo.quincena == 1 else money(mensual - primera)
    return money(empleado.salario * PERIODOS_POR_MES[origen] / PERIODOS_POR_MES[destino])


def _factor(periodo):
    return Decimal("1") / PERIODOS_POR_MES.get(periodo.tipo.periodicidad.upper(), Decimal("1"))


def _concept(empresa, codigo, nombre, tipo, **flags):
    obj, _ = ConceptoNomina.objects.get_or_create(empresa=empresa, codigo=codigo, defaults={"nombre": nombre, "tipo": tipo, "activo": True, **flags})
    return obj


def _canonical_concepts(empresa):
    return {
        "SALARIO": _concept(empresa, "SALARIO", "Salario ordinario", "INGRESO", gravable=True, cotiza_tss=True, cotiza_infotep=True, acumula_regalia=True, origen="SALARIO"),
        "HORA_EXTRA": _concept(empresa, "HORA_EXTRA", "Horas extra aprobadas", "INGRESO", gravable=True, origen="ASISTENCIA"),
        "AFP": _concept(empresa, "AFP", "AFP/SVDS trabajador", "DEDUCCION", origen="LEGAL"),
        "SFS": _concept(empresa, "SFS", "SFS trabajador", "DEDUCCION", origen="LEGAL"),
        "ISR": _concept(empresa, "ISR", "ISR asalariado", "DEDUCCION", origen="LEGAL"),
        "PRESTAMO": _concept(empresa, "PRESTAMO", "Préstamos y descuentos", "DEDUCCION", origen="PRESTAMO"),
        "SFS_PATRONAL": _concept(empresa, "SFS_PATRONAL", "SFS empleador", "APORTE", origen="LEGAL"),
        "SVDS_PATRONAL": _concept(empresa, "SVDS_PATRONAL", "SVDS empleador", "APORTE", origen="LEGAL"),
        "SRL": _concept(empresa, "SRL", "Riesgos laborales", "APORTE", origen="LEGAL"),
        "INFOTEP": _concept(empresa, "INFOTEP", "INFOTEP empleador", "APORTE", origen="LEGAL"),
    }


def _add_line(detail, concept, amount, **snapshot):
    if money(amount) != ZERO:
        LineaDetalleNomina.objects.create(detalle=detail, concepto=concept, monto=money(amount), snapshot=snapshot)


def _contrato_aplicable(empleado, periodo):
    contratos = ContratoEmpleado.objects.filter(
        empresa=empleado.empresa,
        empleado=empleado,
        inicio__lte=periodo.hasta,
    ).filter(Q(fin__isnull=True) | Q(fin__gte=periodo.desde)).exclude(
        estado__in=("BORRADOR", "CANCELADO", "ANULADO")
    )
    if contratos.count() > 1:
        raise ValidationError("Existen contratos vigentes solapados para el período.")
    contrato = contratos.first()
    if contrato and money(contrato.salario) != money(empleado.salario):
        raise ValidationError(
            "El salario del contrato vigente no coincide con el maestro del empleado."
        )
    return contrato


def _validar_incidencias_laborales(empleado, periodo):
    if empleado.fecha_ingreso > periodo.desde:
        raise ValidationError(
            "El ingreso ocurre dentro del período y no existe una política de prorrateo confirmada."
        )
    salida = SalidaEmpleado.objects.filter(empresa=empleado.empresa, empleado=empleado).first()
    from .episodios import vigente
    if salida and salida.fecha_salida <= periodo.hasta and not vigente(empleado, salida, periodo):
        raise ValidationError(
            "La salida laboral afecta el período y no existe una política de prorrateo confirmada."
        )
    if AusenciaEmpleado.objects.filter(
        empresa=empleado.empresa, empleado=empleado, fecha__range=(periodo.desde, periodo.hasta)
    ).exists():
        raise ValidationError(
            "Existen ausencias en el período sin una política salarial confirmada."
        )
    if LicenciaEmpleado.objects.filter(
        empresa=empleado.empresa, empleado=empleado, estado="APROBADA",
        desde__lte=periodo.hasta, hasta__gte=periodo.desde,
    ).exists():
        raise ValidationError(
            "Existe una licencia aprobada en el período sin una política salarial confirmada."
        )
    return _contrato_aplicable(empleado, periodo)


def _datos_referencia_historica(empresa, empleado, periodo):
    historicos = list(
        detalles_quincenales_del_ciclo(
            empresa=empresa, empleado=empleado, ciclo=periodo.ciclo
        ).exclude(nomina__periodo=periodo)
    )
    if not historicos:
        return None
    distribuciones = [detalle.snapshot.get("salary_distribution") or {} for detalle in historicos]
    requeridos = {
        "salario_mensual", "frecuencia_salario", "frecuencia_pago", "moneda",
        "calendario_version", "regla_reparto_version",
    }
    if any(not requeridos.issubset(datos) for datos in distribuciones):
        raise ValidationError(
            "Existe una quincena histórica sin referencia salarial suficiente; requiere revisión."
        )
    primero = distribuciones[0]
    comparables = tuple(sorted(requeridos))
    if any(tuple(datos[campo] for campo in comparables) != tuple(primero[campo] for campo in comparables) for datos in distribuciones[1:]):
        raise ValidationError(
            "Las quincenas históricas del ciclo contienen referencias salariales incompatibles."
        )
    return primero


def _referencia_salario_ciclo(*, empresa, empleado, periodo, contrato):
    if (empleado.frecuencia_salario or "").upper() != "MENSUAL" or periodo.tipo.periodicidad.upper() != "QUINCENAL":
        return None
    empleado_bloqueado = Empleado.objects.select_for_update().get(pk=empleado.pk, empresa=empresa)
    referencia = ReferenciaSalarioCiclo.objects.select_for_update().filter(
        empresa=empresa, empleado=empleado_bloqueado, ciclo=periodo.ciclo
    ).first()
    moneda = (getattr(empresa, "moneda", "DOP") or "DOP").upper()
    actual = {
        "salario_mensual": str(money(empleado_bloqueado.salario)),
        "frecuencia_salario": (empleado_bloqueado.frecuencia_salario or "MENSUAL").upper(),
        "frecuencia_pago": (empleado_bloqueado.frecuencia_pago or "").upper(),
        "moneda": moneda,
        "calendario_version": periodo.calendario_version,
        "regla_reparto_version": REPARTO_MENSUAL_QUINCENAL_VERSION,
    }
    if referencia:
        esperado = {
            "salario_mensual": str(money(referencia.salario_mensual)),
            "frecuencia_salario": referencia.frecuencia_salario,
            "frecuencia_pago": referencia.frecuencia_pago,
            "moneda": referencia.moneda,
            "calendario_version": referencia.calendario_version,
            "regla_reparto_version": referencia.regla_reparto_version,
        }
        if actual != esperado:
            raise ValidationError(
                "La referencia salarial o el calendario cambió después de iniciar el ciclo mensual."
            )
        return referencia

    historica = _datos_referencia_historica(empresa, empleado_bloqueado, periodo)
    datos = historica or actual
    if historica and {campo: datos[campo] for campo in actual} != actual:
        raise ValidationError(
            "La referencia histórica del ciclo no coincide con el maestro vigente; requiere revisión."
        )
    return ReferenciaSalarioCiclo.objects.create(
        empresa=empresa,
        empleado=empleado_bloqueado,
        ciclo=periodo.ciclo,
        salario_mensual=money(datos["salario_mensual"]),
        frecuencia_salario=datos["frecuencia_salario"],
        frecuencia_pago=datos["frecuencia_pago"],
        moneda=datos["moneda"],
        calendario_version=datos["calendario_version"],
        regla_reparto_version=datos["regla_reparto_version"],
        contrato=contrato,
        origen="HISTORICO" if historica else ("CONTRATO" if contrato else "EMPLEADO"),
        snapshot_origen={
            "empleado_id": empleado_bloqueado.pk,
            "contrato_id": contrato.pk if contrato else None,
            "salario_maestro": str(money(empleado_bloqueado.salario)),
        },
    )


def _registrar_incidencia(payroll, empleado, codigo, error):
    mensaje = "; ".join(error.messages) if isinstance(error, ValidationError) else str(error)
    IncidenciaCalculoNomina.objects.update_or_create(
        nomina=payroll,
        empleado=empleado,
        codigo=codigo,
        defaults={
            "mensaje": mensaje,
            "bloqueante": True,
            "snapshot": {"empleado_id": empleado.pk, "codigo": empleado.codigo},
        },
    )


@transaction.atomic
def process_payroll(*, empresa, periodo, usuario=None):
    if periodo.empresa_id != empresa.pk or periodo.tipo.empresa_id != empresa.pk:
        raise ValidationError("El período y su tipo deben pertenecer a la empresa efectiva.")
    validar_configuracion_periodo(periodo)
    payroll, _ = Nomina.objects.select_for_update().get_or_create(empresa=empresa, periodo=periodo, defaults={"numero": f"NOM-{periodo.pk:06d}"})
    if payroll.estado in {"APROBADA", "CERRADA", "PAGADA", "REVERSADA"}:
        raise ValidationError("Una nómina aprobada o cerrada no puede recalcularse.")
    legal = ensure_legal_parameters(empresa, periodo.hasta)
    legal_snapshot, concepts, factor = parameter_snapshot(legal), _canonical_concepts(empresa), _factor(periodo)
    totals = {key: ZERO for key in ("gross", "deductions", "net", "afp", "sfs", "isr", "other_deductions", "employer")}
    payroll.incidencias_calculo.all().delete()
    CuotaPrestamoEmpleado.objects.filter(nomina=payroll, estado="PROVISIONAL").delete()
    payroll.aplicaciones_obligaciones.filter(estado="PROVISIONAL").delete()
    HoraExtra.objects.filter(empresa=empresa, nomina_id=payroll.pk, estado="APLICADA").update(
        estado="APROBADA", nomina_id=None
    )
    employees = empleados_elegibles_periodo(empresa, periodo)
    processed_employee_ids = []
    for employee in employees.select_related("puesto", "departamento"):
        try:
            # Serializa el cálculo del empleado: dos lotes concurrentes no pueden
            # remunerar los mismos días ordinarios antes de observarse entre sí.
            employee = Empleado.objects.select_for_update().get(pk=employee.pk, empresa=empresa)
            contrato = _validar_incidencias_laborales(employee, periodo)
            if periodo.naturaleza == "ORDINARIA" and nominas_ordinarias_solapadas(
                empresa=empresa, periodo=periodo, empleado=employee, excluir_nomina=payroll
            ).exists():
                raise ValidationError(
                    "El empleado ya tiene salario ordinario en otro período que solapa estos días."
                )
            from .episodios import tramo
            cambio = tramo(employee, periodo)
            referencia = None if cambio else _referencia_salario_ciclo(
                empresa=empresa, empleado=employee, periodo=periodo, contrato=contrato
            )
            salary_period = salario_ordinario_periodo(
                employee,
                periodo,
                salario_referencia=cambio[0].salario if cambio else (referencia.salario_mensual if referencia else None),
            )
        except ValidationError as error:
            _registrar_incidencia(payroll, employee, "EMPLEADO_NO_CALCULABLE", error)
            continue
        processed_employee_ids.append(employee.pk)
        additions = list(NovedadNomina.objects.filter(empresa=empresa, empleado=employee, periodo=periodo, estado="APROBADA").select_related("concepto"))
        extras = HoraExtra.objects.filter(empresa=empresa, empleado=employee, fecha__range=(periodo.desde, periodo.hasta)).filter(Q(estado="APROBADA") | Q(estado="APLICADA", nomina_id=payroll.pk))
        overtime = money(extras.aggregate(value=Sum("monto"))["value"] or ZERO)
        other_income = money(sum((n.monto for n in additions if n.concepto.tipo == "INGRESO"), ZERO))
        loan_deductions, loan_quotas = provision_payroll_loans(payroll=payroll, employee=employee)
        manual_employer = money(sum((n.monto for n in additions if n.concepto.tipo == "APORTE"), ZERO))
        gross = money(salary_period + overtime + other_income)
        periodicity = periodo.tipo.periodicidad.upper()
        monthly_flow = periodo.naturaleza == "ORDINARIA" and periodicity in {"MENSUAL", "QUINCENAL"}
        salario_origen = referencia.salario_mensual if referencia else money(salary_period / factor)
        if cambio:
            # Dos contratos, un solo ciclo fiscal y dos porciones ordinarias realmente devengadas.
            salario_origen = money(cambio[1].salario_periodo + salary_period)
        monthly_additions = additions
        monthly_overtime = overtime
        if monthly_flow and periodo.ciclo:
            monthly_additions = list(NovedadNomina.objects.filter(
                empresa=empresa,
                empleado=employee,
                periodo__ciclo=periodo.ciclo,
                periodo__naturaleza="ORDINARIA",
                estado="APROBADA",
            ).select_related("concepto"))
            next_month = (periodo.ciclo.replace(day=28) + timedelta(days=4)).replace(day=1)
            month_end = next_month - timedelta(days=1)
            monthly_overtime = money(HoraExtra.objects.filter(
                empresa=empresa,
                empleado=employee,
                fecha__range=(periodo.ciclo, month_end),
                estado__in=("APROBADA", "APLICADA"),
            ).aggregate(value=Sum("monto"))["value"] or ZERO)
        # Solo el flujo de ciclo ya acumula el mes. Para una semana, convertir
        # también las variables antes de los topes y del reparto al período.
        scale = factor if periodicity == "SEMANAL" else Decimal("1")
        monthly_overtime = money(monthly_overtime / scale)

        def monthly_income(flag):
            amount = sum((n.monto for n in monthly_additions
                          if n.concepto.tipo == "INGRESO" and getattr(n.concepto, flag)), ZERO)
            return amount / scale

        tss_base_month = money(salario_origen + monthly_income("cotiza_tss"))
        infotep_base_month = money(salario_origen + monthly_income("cotiza_infotep"))
        monthly_tss_base, monthly_infotep_base = tss_base_month, infotep_base_month
        monthly_afp = money(min(monthly_tss_base, legal.tope_svds) * legal.afp_empleado)
        monthly_sfs = money(min(monthly_tss_base, legal.tope_sfs) * legal.sfs_empleado)
        taxable_month = max(money(
            salario_origen + monthly_overtime
            + monthly_income("gravable")
            - monthly_afp - monthly_sfs
        ), ZERO)
        annual_isr = calculate_isr_annual(taxable_month * 12, legal.escala_isr)
        monthly_isr = money(annual_isr / 12)
        monthly_sfs_employer = money(min(monthly_tss_base, legal.tope_sfs) * legal.sfs_empleador)
        monthly_svds_employer = money(min(monthly_tss_base, legal.tope_svds) * legal.svds_empleador)
        from .bases import riesgo, participacion
        tasa, clasificacion = riesgo(empresa, periodo, legal)
        monthly_srl_employer = money(min(monthly_tss_base, legal.tope_srl) * tasa)
        beneficios, cuota_beneficios = participacion(empresa, employee, periodo, additions)
        monthly_infotep_employer = money(monthly_infotep_base * legal.infotep_empleador)
        legal_targets = {
            "AFP": monthly_afp,
            "SFS": monthly_sfs,
            "ISR": monthly_isr,
            "SFS_PATRONAL": monthly_sfs_employer,
            "SVDS_PATRONAL": monthly_svds_employer,
            "SRL": monthly_srl_employer,
            "INFOTEP": monthly_infotep_employer,
        }
        legal_applications = []
        if monthly_flow:
            legal_period_values = {}
            for code, target in legal_targets.items():
                amount, application = provision_monthly_obligation(
                    payroll=payroll,
                    employee=employee,
                    concept=concepts[code],
                    identity=f"LEGAL:{code}",
                    monthly_amount=target,
                    distribution="AMBAS",
                    snapshot={"parametro_id": legal.pk, "parametro_version": legal.version, "importe_mensual": str(target)},
                )
                legal_period_values[code] = amount
                legal_applications.append(application)
            afp, sfs, isr = legal_period_values["AFP"], legal_period_values["SFS"], legal_period_values["ISR"]
            sfs_employer = legal_period_values["SFS_PATRONAL"]
            svds_employer = legal_period_values["SVDS_PATRONAL"]
            srl_employer = legal_period_values["SRL"]
            infotep_employer = legal_period_values["INFOTEP"]
        else:
            afp, sfs, isr = money(monthly_afp * factor), money(monthly_sfs * factor), money(monthly_isr * factor)
            sfs_employer = money(monthly_sfs_employer * factor)
            svds_employer = money(monthly_svds_employer * factor)
            srl_employer = money(monthly_srl_employer * factor)
            infotep_employer = money(monthly_infotep_employer * factor)
        configured_deductions, configured_applications = provision_employee_assignments(
            payroll=payroll, employee=employee, monthly_salary=salario_origen
        ) if monthly_flow else (ZERO, [])
        other_deductions = money(
            sum((n.monto for n in additions if n.concepto.tipo == "DEDUCCION"), ZERO)
            + loan_deductions + configured_deductions + cuota_beneficios
        )
        deductions = money(afp + sfs + isr + other_deductions)
        employer_total = money(sfs_employer + svds_employer + srl_employer + infotep_employer + manual_employer)
        net = money(gross - deductions)
        if net < ZERO:
            raise ValidationError(f"Las deducciones de {employee.codigo} producirían un neto negativo.")
        snapshot = {
            "employee": {
                "codigo": employee.codigo,
                "identificacion": employee.identificacion,
                "nombre": f"{employee.nombres} {employee.apellidos}",
                "puesto": employee.puesto.nombre,
                "fecha_ingreso": employee.fecha_ingreso.isoformat(),
                "salario_origen": str(money(salario_origen)),
                "frecuencia_salario": employee.frecuencia_salario,
                "frecuencia_pago": employee.frecuencia_pago,
                "salario_mensual": str(money(salario_origen)) if employee.frecuencia_salario == "MENSUAL" else None,
            },
            "period": {
                "desde": periodo.desde.isoformat(),
                "hasta": periodo.hasta.isoformat(),
                "periodicidad": periodo.tipo.periodicidad,
                "factor": str(factor),
                "ciclo": periodo.ciclo.isoformat() if periodo.ciclo else None,
                "quincena": periodo.quincena,
                "corte_novedades": periodo.corte_novedades.isoformat() if periodo.corte_novedades else None,
                "fecha_pago_prevista": periodo.fecha_pago_prevista.isoformat() if periodo.fecha_pago_prevista else None,
                "fecha_pago_efectiva": periodo.fecha_pago_efectiva.isoformat() if periodo.fecha_pago_efectiva else None,
                "calendario_version": periodo.calendario_version,
            },
            "salary_distribution": {
                "salario_mensual": str(money(salario_origen)),
                "frecuencia_salario": referencia.frecuencia_salario if referencia else employee.frecuencia_salario,
                "frecuencia_pago": referencia.frecuencia_pago if referencia else employee.frecuencia_pago,
                "moneda": referencia.moneda if referencia else (getattr(empresa, "moneda", "DOP") or "DOP"),
                "calendario_version": periodo.calendario_version,
                "regla_reparto_version": referencia.regla_reparto_version if referencia else "CONVERSION_FRECUENCIA_VIGENTE",
                "referencia_id": referencia.pk if referencia else None,
                "porcion_ordinaria": str(salary_period),
            },
            "legal": {**legal_snapshot, "srl_aplicado": clasificacion},
            "tramo": ({"acto": cambio[0].pk, "contrato": cambio[0].contrato_id,
                       "salario": str(cambio[0].salario), "anterior": cambio[1].pk,
                       "continuidad": cambio[0].continuidad} if cambio else None),
            "bases": {
                "tss_mensual": str(monthly_tss_base),
                "infotep_mensual": str(monthly_infotep_base),
                "participacion_periodo": str(beneficios),
                "riesgo": clasificacion,
                "isr_mensual": str(taxable_month),
                "isr_anual": str(taxable_month * 12),
                "isr_anual_calculado": str(annual_isr),
            },
        }
        detail, _ = DetalleNominaEmpleado.objects.update_or_create(nomina=payroll, empleado=employee, defaults={"ingresos": gross, "deducciones": deductions, "aportes": employer_total, "neto": net, "salario_periodo": salary_period, "horas_extra": overtime, "otros_ingresos": other_income, "afp_empleado": afp, "sfs_empleado": sfs, "isr": isr, "otros_descuentos": other_deductions, "sfs_empleador": sfs_employer, "svds_empleador": svds_employer, "srl_empleador": srl_employer, "infotep_empleador": infotep_employer, "snapshot": snapshot, "alerta": ""})
        for application in [*legal_applications, *configured_applications]:
            application.detalle = detail
            application.save(update_fields=("detalle",))
        detail.lineas.all().delete()
        _add_line(detail, concepts["SALARIO"], salary_period, fuente="salario_empleado", gravable=True, cotiza_tss=True)
        _add_line(detail, concepts["HORA_EXTRA"], overtime, fuente="horas_extra_aprobadas", ids=list(extras.values_list("pk", flat=True)), gravable=True, cotiza_tss=False)
        for addition in additions:
            _add_line(detail, addition.concepto, addition.monto, fuente="novedad_nomina", novedad_id=addition.pk, gravable=addition.concepto.gravable, cotiza_tss=addition.concepto.cotiza_tss)
        if cuota_beneficios:
            from .bases import aporte_personal
            aporte = aporte_personal(empresa)
            _add_line(detail, aporte, cuota_beneficios, fuente="beneficios_art24", base=str(beneficios), tasa="0.005")
        for quota in loan_quotas:
            _add_line(detail, concepts["PRESTAMO"], quota.monto, fuente="prestamo", prestamo_id=quota.prestamo_id, cuota_id=quota.pk, numero=quota.numero, total=quota.prestamo.cuotas, saldo_posterior=str(quota.saldo_posterior))
        for application in configured_applications:
            _add_line(
                detail,
                application.obligacion.concepto,
                application.aplicado,
                fuente="obligacion_mensual",
                obligacion_id=application.obligacion_id,
                importe_mensual=str(application.obligacion.importe_mensual),
                programado_q1=str(application.obligacion.programado_q1),
                programado_q2=str(application.obligacion.programado_q2),
            )
        for code, amount in (("AFP", afp), ("SFS", sfs), ("ISR", isr), ("SFS_PATRONAL", sfs_employer), ("SVDS_PATRONAL", svds_employer), ("SRL", srl_employer), ("INFOTEP", infotep_employer)):
            _add_line(detail, concepts[code], amount, fuente="motor_legal", parametro_version=legal.version,
                      riesgo=clasificacion if code=="SRL" else None)
        extras.filter(estado="APROBADA").update(estado="APLICADA", nomina_id=payroll.pk)
        for key, value in (("gross", gross), ("deductions", deductions), ("net", net), ("afp", afp), ("sfs", sfs), ("isr", isr), ("other_deductions", other_deductions), ("employer", employer_total)):
            totals[key] += value
    payroll.detalles.exclude(empleado_id__in=processed_employee_ids).delete()
    payroll.total_ingresos, payroll.total_deducciones, payroll.total_neto = money(totals["gross"]), money(totals["deductions"]), money(totals["net"])
    payroll.total_afp, payroll.total_sfs, payroll.total_isr = money(totals["afp"]), money(totals["sfs"]), money(totals["isr"])
    payroll.total_otros_descuentos, payroll.total_aportes_patronales = money(totals["other_deductions"]), money(totals["employer"])
    payroll.requiere_revision = payroll.incidencias_calculo.filter(bloqueante=True).exists()
    payroll.snapshot_reglas = {
        **legal_snapshot,
        "reparto_salario": REPARTO_MENSUAL_QUINCENAL_VERSION,
        "calendario_version": periodo.calendario_version,
    }
    payroll.estado = "CALCULADA"
    payroll.save()
    return payroll


def resumen_ciclo_quincenal(payroll):
    periodo = payroll.periodo
    if periodo.tipo.periodicidad.upper() != "QUINCENAL" or not periodo.ciclo:
        return []
    empleados_ids = set(payroll.detalles.values_list("empleado_id", flat=True))
    empleados_ids.update(
        payroll.incidencias_calculo.exclude(empleado_id=None).values_list("empleado_id", flat=True)
    )
    referencias = ReferenciaSalarioCiclo.objects.filter(
        empresa=payroll.empresa,
        ciclo=periodo.ciclo,
        empleado_id__in=empleados_ids,
    ).select_related("empleado")
    detalles = DetalleNominaEmpleado.objects.filter(
        nomina__empresa=payroll.empresa,
        empleado_id__in=empleados_ids,
        nomina__periodo__ciclo=periodo.ciclo,
        nomina__periodo__naturaleza="ORDINARIA",
        nomina__periodo__tipo__periodicidad="QUINCENAL",
    ).exclude(nomina__estado="ANULADA").select_related("nomina__periodo")
    por_empleado = {(detalle.empleado_id, detalle.nomina.periodo.quincena): detalle for detalle in detalles}
    filas = []
    for referencia in referencias:
        primera_proyectada = money(referencia.salario_mensual / Decimal("2"))
        segunda_proyectada = money(referencia.salario_mensual - primera_proyectada)
        primera = por_empleado.get((referencia.empleado_id, 1))
        segunda = por_empleado.get((referencia.empleado_id, 2))
        q1 = primera.salario_periodo if primera else primera_proyectada
        q2 = segunda.salario_periodo if segunda else segunda_proyectada
        filas.append({
            "empleado": referencia.empleado,
            "salario_mensual": referencia.salario_mensual,
            "q1": q1,
            "q2": q2,
            "q1_proyectada": primera is None,
            "q2_proyectada": segunda is None,
            "total": money(q1 + q2),
            "diferencia": money(referencia.salario_mensual - q1 - q2),
            "regla": referencia.regla_reparto_version,
        })
    return filas
