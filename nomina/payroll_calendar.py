from calendar import monthrange
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from rrhh.models import Empleado

from .models import DetalleNominaEmpleado, Nomina, PeriodoNomina


REPARTO_MENSUAL_QUINCENAL_VERSION = "MENSUAL_QUINCENAL_V1"


def fin_de_ciclo(ciclo):
    return date(ciclo.year, ciclo.month, monthrange(ciclo.year, ciclo.month)[1])


def _alcance_empleados(periodo, empleados=None):
    """None representa a todos los elegibles; un set representa un lote explícito."""
    if empleados is not None:
        ids = {item.pk if hasattr(item, "pk") else int(item) for item in empleados}
        return ids or None
    if periodo.pk and periodo.empleados.exists():
        return set(periodo.empleados.values_list("pk", flat=True))
    return None


def _alcances_solapan(izquierdo, derecho):
    return izquierdo is None or derecho is None or bool(izquierdo & derecho)


def validar_configuracion_periodo(periodo, *, validar_pares=True, empleados=None):
    errores = {}
    if not periodo.desde or not periodo.hasta:
        return
    if periodo.desde > periodo.hasta:
        errores["hasta"] = "La fecha final no puede preceder a la fecha inicial."
    periodicidad = (periodo.tipo.periodicidad if periodo.tipo_id else "").upper()
    if periodicidad != "QUINCENAL":
        if periodo.quincena:
            errores["quincena"] = "La identidad de quincena solo corresponde a períodos quincenales."
        if errores:
            raise ValidationError(errores)
        return

    requeridos = {
        "ciclo": periodo.ciclo,
        "quincena": periodo.quincena,
        "corte_novedades": periodo.corte_novedades,
        "fecha_pago_prevista": periodo.fecha_pago_prevista,
        "calendario_version": periodo.calendario_version,
    }
    for campo, valor in requeridos.items():
        if not valor:
            errores[campo] = "Este dato es obligatorio para una nómina quincenal."
    if errores:
        raise ValidationError(errores)
    if periodo.ciclo.day != 1:
        errores["ciclo"] = "El ciclo debe identificarse con el primer día del mes."
    ciclo_hasta = fin_de_ciclo(periodo.ciclo)
    if not (periodo.ciclo <= periodo.desde <= periodo.hasta <= ciclo_hasta):
        errores["desde"] = "El devengo quincenal debe permanecer dentro del ciclo mensual indicado."
    if not (periodo.desde <= periodo.corte_novedades <= periodo.hasta):
        errores["corte_novedades"] = "El corte de novedades debe estar dentro del rango de devengo."
    if periodo.fecha_pago_prevista < periodo.desde:
        errores["fecha_pago_prevista"] = "La fecha prevista de pago no puede preceder al devengo."
    if periodo.fecha_pago_efectiva and periodo.fecha_pago_efectiva < periodo.desde:
        errores["fecha_pago_efectiva"] = "La fecha efectiva de pago no puede preceder al devengo."
    if errores:
        raise ValidationError(errores)

    if not validar_pares or not periodo.empresa_id or not periodo.tipo_id:
        return
    candidatos = PeriodoNomina.objects.filter(
        empresa_id=periodo.empresa_id,
        tipo_id=periodo.tipo_id,
        ciclo=periodo.ciclo,
        naturaleza=periodo.naturaleza,
    ).exclude(pk=periodo.pk).prefetch_related("empleados")
    alcance = _alcance_empleados(periodo, empleados)
    pares = [
        candidato for candidato in candidatos
        if _alcances_solapan(alcance, _alcance_empleados(candidato))
    ]
    if any(candidato.quincena == periodo.quincena for candidato in pares):
        raise ValidationError({"quincena": "Ya existe esta quincena para el tipo, ciclo y naturaleza indicados."})
    contrapartes = [
        candidato for candidato in pares
        if candidato.quincena == (1 if periodo.quincena == 2 else 2)
    ]
    for contraparte in contrapartes:
        primera, segunda = (periodo, contraparte) if periodo.quincena == 1 else (contraparte, periodo)
        if primera.desde >= segunda.desde:
            raise ValidationError({"desde": "La primera quincena debe comenzar antes que la segunda."})
        if primera.hasta >= segunda.desde:
            raise ValidationError({"desde": "Las dos quincenas no pueden solaparse."})
        if primera.hasta + timedelta(days=1) != segunda.desde:
            raise ValidationError({"desde": "Las dos quincenas deben cubrir el ciclo sin huecos."})
        if primera.desde != periodo.ciclo or segunda.hasta != ciclo_hasta:
            raise ValidationError({"desde": "Las dos quincenas deben cubrir el ciclo mensual completo."})


def empleados_elegibles_periodo(empresa, periodo):
    empleados = Empleado.objects.filter(
        empresa=empresa,
        estado="ACTIVO",
        fecha_ingreso__lte=periodo.hasta,
    )
    seleccionados = periodo.empleados.filter(empresa=empresa).values_list("pk", flat=True)
    if periodo.empleados.exists():
        empleados = empleados.filter(pk__in=seleccionados)
    return empleados


def nominas_ordinarias_solapadas(*, empresa, periodo, empleado, excluir_nomina=None):
    consulta = Nomina.objects.filter(
        empresa=empresa,
        periodo__naturaleza="ORDINARIA",
        periodo__desde__lte=periodo.hasta,
        periodo__hasta__gte=periodo.desde,
    ).exclude(estado="ANULADA")
    if excluir_nomina:
        consulta = consulta.exclude(pk=excluir_nomina.pk)
    return consulta.filter(detalles__empleado=empleado).distinct()


def detalles_quincenales_del_ciclo(*, empresa, empleado, ciclo):
    return DetalleNominaEmpleado.objects.filter(
        nomina__empresa=empresa,
        empleado=empleado,
        nomina__periodo__ciclo=ciclo,
        nomina__periodo__naturaleza="ORDINARIA",
        nomina__periodo__tipo__periodicidad="QUINCENAL",
    ).exclude(nomina__estado="ANULADA").select_related("nomina__periodo")
