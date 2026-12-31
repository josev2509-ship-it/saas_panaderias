"""Datos canónicos y reglas por documento. No modifica ni recalcula expedientes."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re
import unicodedata

from django.utils import timezone

from .catalogo_gh import CAUSAS, CAMPOS, CAMPOS_ORIGEN, tipo_contrato, hecho_concreto
from .models import ParticipacionCapacitacion

MESES = ("enero febrero marzo abril mayo junio julio agosto septiembre octubre "
         "noviembre diciembre").split()


def fecha(d):
    return f"{d.day} de {MESES[d.month-1]} de {d.year}" if d else ""


def edad(nacio, al):
    if not nacio or not al or nacio >= al:
        return ""
    return al.year - nacio.year - ((al.month, al.day) < (nacio.month, nacio.day))


def importe(monto):
    return f"{monto:,.2f}" if monto is not None else ""


def salario_letras(importe):
    # Enteros, sin convertir a float; escala larga, hasta los 16 dígitos del modelo.
    un = ("cero un dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce "
          "quince dieciséis diecisiete dieciocho diecinueve veinte veintiún veintidós "
          "veintitrés veinticuatro veinticinco veintiséis veintisiete veintiocho veintinueve").split()
    decenas = "0 1 2 treinta cuarenta cincuenta sesenta setenta ochenta noventa".split()
    centenas = ("0 ciento doscientos trescientos cuatrocientos quinientos seiscientos "
                "setecientos ochocientos novecientos").split()

    def en_letras(n):
        if n < 30:
            return un[n]
        if n == 100:
            return "cien"
        for valor, uno, varios in (
            (10**12, "un billón", "billones"), (10**6, "un millón", "millones"),
            (1000, "mil", "mil"), (100, "", ""), (10, "", ""),
        ):
            if n >= valor:
                numero, resto = divmod(n, valor)
                if valor == 100:
                    cifra = centenas[numero]
                elif valor == 10:
                    cifra = decenas[numero]
                    return cifra + (" y " + un[resto] if resto else "")
                else:
                    cifra = uno if numero == 1 else en_letras(numero) + " " + varios
                return cifra + (" " + en_letras(resto) if resto else "")

    unidades, centavos = divmod(int(importe * 100), 100)
    prefijo = en_letras(unidades)
    if unidades and unidades % 1000000 == 0:
        prefijo += " de"
    return f"{prefijo} {'peso dominicano' if unidades == 1 else 'pesos dominicanos'} con {centavos:02d}/100"


def presente(valor):
    if valor is None or isinstance(valor, str) and not valor.strip():
        return False
    base = unicodedata.normalize("NFKD", str(valor)).encode("ascii", "ignore").decode()
    limpio = " ".join(re.findall(r"\w+", base.casefold()))
    return bool(limpio) and limpio not in {
        "n a", "na", "pendiente", "por definir", "sin confirmar", "sin definir",
        "desconocido", "no especificado", "por completar", "no informado", "xxx",
    }


def datos_contrato(s, extras, hoy, errores):
    e, c = s.empleado, s.contrato
    v = {k: extras[k] for k in CAMPOS if extras.get(k)}
    for k in CAMPOS_ORIGEN:
        v[k] = extras.get(k)
    try:
        firma = date.fromisoformat(v.get("fecha_firma", ""))
    except ValueError:
        firma = None
    v.update(
        fecha_firma=fecha(firma), empleado_edad=edad(e.fecha_nacimiento, firma),
        empleado_nacionalidad=e.nacionalidad, empleado_sexo=e.sexo,
        empleado_estado_civil=e.estado_civil, empleado_identificacion=e.identificacion,
        departamento=e.departamento.nombre, centro_trabajo=e.centro.nombre,
        direccion_centro_trabajo=e.centro.direccion or v.get("direccion_centro_trabajo"),
        medio_pago=e.forma_pago, moneda="RD$",
    )
    if not firma or firma != hoy:
        errores.append("Verifique la fecha de firma del día de emisión. El PDF no acredita la firma.")
    if not s.contrato_id:
        errores.append("Elija explícitamente el contrato del expediente y su versión.")
        return v
    if c.empleado_id != e.pk or c.empresa_id != e.empresa_id or (
        c.puesto_id and c.puesto.empresa_id != e.empresa_id
    ):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    if tipo_contrato(c.tipo) != s.tipo or not c.inicio or (s.tipo == "CONTRATO" and c.fin):
        errores.append("La modalidad o vigencia del contrato seleccionado no corresponde al modelo.")
    if c.firmado or c.texto_firmado or c.firmado_en or c.estado in {
        "ANULADO", "RESCINDIDO", "CANCELADO", "VENCIDO", "FINALIZADO", "FIRMADO",
    }:
        errores.append("Registro firmado o cerrado. Consulte el original o registre una nueva versión.")
    if not c.puesto_id or not c.numero.strip() or not c.version:
        errores.append("Complete número, versión y puesto en el contrato seleccionado.")
    if c.salario <= 0 or e.frecuencia_salario != "MENSUAL" or e.frecuencia_pago != "QUINCENAL":
        errores.append("El modelo exige salario bruto mensual positivo y calendario quincenal verificado.")
    v.update(
        fecha_inicio=fecha(c.inicio), fecha_fin=fecha(c.fin),
        puesto=c.puesto.nombre if c.puesto_id else "",
        salario_mensual_numero=importe(c.salario) if c.salario > 0 else "",
        salario_mensual_letras=salario_letras(c.salario) if c.salario > 0 else "",
    )
    fuentes = {"horario_detallado": c.jornada, "funciones_principales": c.objeto,
               "centro_trabajo": c.lugar_prestacion, "anexos_contrato": c.anexos}
    for k, valor in fuentes.items():
        if valor.strip():
            v[k] = valor.strip()
    if not c.lugar_prestacion.strip():
        errores.append("Complete el lugar de prestación en el contrato; no se presume el del perfil.")
    if s.tipo == "TEMPORAL":
        causa = extras.get("causa_temporal_categoria")
        v["causa_temporal_categoria"] = CAUSAS.get(causa, "")
        v["causa_temporal_descripcion"] = c.motivo_temporal.strip()
        if not c.inicio or not c.fin or c.fin < c.inicio or c.fin < hoy:
            errores.append("Se requieren inicio y fin temporal compatibles, sin vencimiento anterior a la emisión.")
        else:
            v["duracion_temporal"] = f"{(c.fin-c.inicio).days+1} días naturales, contando ambos extremos"
        if not hecho_concreto(c.motivo_temporal):
            errores.append("Documente hechos específicos del período en el contrato temporal, no una causa genérica.")
        if not hecho_concreto(v.get("causa_temporal_soporte")):
            errores.append("Identifique el soporte verificable de la causa temporal y su referencia.")
        if causa != "SUSTITUCION":
            v["datos_sustitucion"] = "no corresponde a la causa seleccionada"
        elif not hecho_concreto(v.get("datos_sustitucion")):
            errores.append("Identifique la persona sustituida y su puesto.")
    return v


def datos_carta(s, extras, hoy, errores):
    e = s.empleado
    tipo = s.tipo
    if tipo in {"LABORAL", "BANCARIA", "CONSULAR", "ANEXO"} and (
        e.estado != "ACTIVO" or e.fecha_ingreso > hoy
    ):
        errores.append("La constancia requiere una relación laboral activa a la fecha de emisión.")
    datos = {
        "nombre_completo_colaborador": f"{e.nombres} {e.apellidos}".strip(),
        "nombre_puesto": e.puesto.nombre, "nombre_area": e.departamento.nombre,
        "numero_documento_identidad": e.identificacion,
        "tipo_documento_identidad": extras.get("tipo_documento_identidad"),
        "fecha_ingreso": fecha(e.fecha_ingreso),
    }
    if tipo in ("LABORAL", "BANCARIA", "CONSULAR", "ANEXO"):
        from .models import SalidaEmpleado
        if SalidaEmpleado.objects.filter(
            empresa=s.empresa, empleado=e, estado__in=("APROBADA", "FINALIZADA", "ACTIVO"),
            fecha_salida__lte=hoy
        ).exists():
            errores.append("El expediente registra una salida efectiva; revise la relación laboral.")
    if tipo == "BANCARIA":
        banco = s.entidad_financiera
        datos["nombre_entidad_bancaria"] = banco.nombre if banco and banco.activo else ""
    if tipo == "CONSULAR":
        datos.update(nombre_mision_consular=s.destinatario, pais_destino=s.pais_destino)
    if tipo == "ANEXO":
        from .models import DescripcionPuesto
        descripcion = DescripcionPuesto.objects.filter(
            empresa=s.empresa, puesto=e.puesto, activa=True, vigente_desde__lte=hoy,
        ).order_by("-vigente_desde", "-version").first()
        superior = e.supervisor
        if superior and (superior.empresa_id != e.empresa_id or superior.puesto.empresa_id != e.empresa_id):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        if descripcion:
            datos.update(fecha_referencia_funciones=fecha(descripcion.vigente_desde),
                         funciones_aprobadas=descripcion.funciones, version_puesto=descripcion.version)
        datos["cargo_o_area_supervision"] = (
            superior.puesto.nombre if superior and superior.estado == "ACTIVO" else ""
        )
    if tipo in ("VACACIONES", "LICENCIA"):
        from django.shortcuts import get_object_or_404
        from django.contrib.contenttypes.models import ContentType
        from auditoria.models import EventoAuditoria
        from .models import SolicitudVacacion, LicenciaEmpleado
        if s.preparacion.get("aprobacion") in (None, ""):
            errores.append("Seleccione el período aprobado del expediente para preparar esta constancia.")
            return datos
        modelo = SolicitudVacacion if tipo == "VACACIONES" else LicenciaEmpleado
        registro = get_object_or_404(modelo, pk=s.preparacion.get("aprobacion"), empresa=s.empresa, empleado=e)
        # No get_for_model: una consulta no crea ContentType. No usar creado_en
        # como fecha de aprobación, ni el estado por defecto como respaldo.
        ct = ContentType.objects.get_by_natural_key(modelo._meta.app_label, modelo._meta.model_name)
        traza = EventoAuditoria.objects.filter(
            empresa=s.empresa, content_type=ct, object_id=registro.pk, modulo="rrhh",
            accion=EventoAuditoria.Accion.CAMBIAR_ESTADO,
        ).order_by("-fecha", "-pk").first()
        if (registro.estado != "APROBADA" or registro.desde > registro.hasta or not traza
                or not traza.usuario_id or (traza.datos_nuevos or {}).get("estado") != "APROBADA"
                or (traza.datos_anteriores or {}).get("estado") in (None, "APROBADA")
                or traza.fecha < registro.creado_en or traza.fecha > timezone.now()
                or EventoAuditoria.objects.filter(
                    empresa=s.empresa, content_type=ct, object_id=registro.pk, fecha__gt=traza.fecha,
                    accion=EventoAuditoria.Accion.EDITAR).exists()):
            errores.append("No hay aprobación inequívoca y vigente de este período con responsable y fecha.")
        else:
            aprobada = fecha(timezone.localtime(traza.fecha).date())
            datos.update(fuente_aprobacion=traza.pk, aprobador=traza.usuario_id)
            if tipo == "VACACIONES":
                datos.update(fecha_aprobacion_vacaciones=aprobada,
                             fecha_inicio_vacaciones=fecha(registro.desde),
                             fecha_fin_vacaciones=fecha(registro.hasta))
            else:
                datos.update(fecha_aprobacion_permiso_licencia=aprobada,
                             denominacion_permiso_licencia=registro.tipo,
                             inicio_permiso_licencia=fecha(registro.desde),
                             fin_permiso_licencia=fecha(registro.hasta))
    if tipo == "CAPACITACION":
        from django.shortcuts import get_object_or_404
        if s.preparacion.get("curso") in (None, ""):
            errores.append("Seleccione la participación documentada del expediente para preparar esta constancia.")
            return datos
        participacion = get_object_or_404(
            ParticipacionCapacitacion.objects.select_related("capacitacion"), empleado=e,
            pk=s.preparacion.get("curso"), capacitacion__empresa=s.empresa,
        )
        curso = participacion.capacitacion
        if (curso.fin < curso.inicio or curso.fin > hoy or participacion.resultado.upper().strip()
                not in {"ASISTIÓ", "ASISTIO", "APROBADO", "COMPLETADO", "COMPLETADA", "APROBADA"}):
            errores.append("No consta participación finalizada y verificada en esa actividad.")
        datos.update(
            nombre_completo_participante=datos["nombre_completo_colaborador"],
            nombre_capacitacion=curso.nombre, entidad_organizadora=curso.institucion,
            fecha_inicio_capacitacion=fecha(curso.inicio), fecha_fin_capacitacion=fecha(curso.fin),
        )
    if tipo == "EXPEDIENTE":
        soportes = e.documentos_rrhh.filter(empresa=s.empresa).order_by("pk")
        movimientos = e.historial.order_by("fecha", "pk")
        datos.update(
            referencia_expediente=e.codigo,
            fecha_hora_consulta=timezone.localtime(s.creado_en).strftime("%d/%m/%Y %H:%M") if s.pk else "",
            usuario_consulta_identificado=s.preparacion.get("responsable", ""),
            identificacion_segun_permiso="Terminación " + e.identificacion[-4:] if e.identificacion else "",
            estado_laboral_confirmado=e.estado,
            bloque_salarial_segun_permiso="No se incluye información salarial en esta ficha.",
            tabla_documentos_expediente="\n".join(
                f"{x.tipo} · v{x.version} · {x.estado}" for x in soportes
            ) or "Sin documentos de personal registrados en este apartado.",
            resumen_movimientos_confirmados="\n".join(
                f"{fecha(x.fecha.date())} · {x.accion}" for x in movimientos
            ) or "Sin movimientos en el historial consultado.",
        )
    return datos


def datos_calculo(s, hoy, errores):
    """Solo resultados existentes y conciliables. No calcular derechos ni declarar pagos."""
    from django.shortcuts import get_object_or_404
    from nomina.models import LiquidacionLaboral, RegaliaPascual
    persona = s.empleado
    valores = {}
    filtros = dict(empresa=s.empresa, empleado=persona)
    if s.tipo == "LIQUIDACION":
        obj = get_object_or_404(LiquidacionLaboral, pk=s.preparacion.get("liquidacion"), **filtros)
        info = obj.snapshot if isinstance(obj.snapshot, dict) else {}
        filas = list(obj.prestaciones.order_by("pk"))
        try:
            empleado = info["employee"]
            if not isinstance(empleado, dict) or not isinstance(info["items"], list):
                raise ValueError
            promedio = Decimal(info["salary"]["average_monthly"])
            desglose = [(x["type"], Decimal(x["amount"])) for x in info["items"]]
            if not promedio.is_finite() or any(not monto.is_finite() for _, monto in desglose):
                raise ValueError
        except (TypeError, KeyError, ValueError, InvalidOperation):
            errores.append("Falta el desglose validado en el cálculo original. Revise Prestaciones.")
            return {}
        if (obj.requiere_revision or obj.estado not in ("CALCULADA", "APROBADA", "PAGADA")
                or not obj.fecha_salida or obj.fecha_salida > hoy or not filas
                or not empleado.get("fecha_ingreso") or empleado.get("codigo") != persona.codigo
                or empleado.get("identificacion") != persona.identificacion
                or promedio != obj.salario_promedio
                or str(obj.fecha_salida) != info.get("exit_date")
                or sum(p.monto for p in filas) != obj.total
                or [(f.tipo, f.monto) for f in filas] != desglose):
            errores.append("El cálculo no tiene referencia, versión o detalle conciliable. Revise Prestaciones.")
        # El promedio utilizado por el cálculo no es necesariamente un salario base.
        from nomina.models import ReferenciaSalarioCiclo
        base = ReferenciaSalarioCiclo.objects.filter(
            **filtros, ciclo=obj.fecha_salida.replace(day=1),
        ).first() if obj.fecha_salida else None
        if not base or base.moneda != "DOP" or base.frecuencia_salario != "MENSUAL":
            errores.append("Falta referencia salarial mensual congelada para ese mes y empresa.")
        valores.update(
            referencia_calculo=f"LIQ-{obj.pk} · {obj.estado}", fecha_calculo=fecha(obj.fecha),
            fecha_corte_calculo=fecha(obj.fecha_salida), fecha_ingreso_calculo=empleado.get("fecha_ingreso"),
            moneda_calculo="RD$", salario_base_bruto_mensual_calculo=importe(base.salario_mensual) if base else "",
            frecuencia_pago_verificada=base.frecuencia_pago if base else "",
            tabla_conceptos_calculados="\n".join(f"{p.tipo} · {importe(p.monto)}" for p in filas),
            total_bruto_calculado=importe(obj.total),
            total_ajustes_deducciones_documentados="sin ajustes en este desglose",
            total_neto_calculado=importe(obj.total),
            bloque_pagos_y_saldo_conciliados="Pendiente de conciliación. No se certifican pagos ni saldos.",
        )
    else:
        obj = get_object_or_404(RegaliaPascual, pk=s.preparacion.get("regalia"), **filtros)
        if (obj.requiere_revision or not obj.regla_version or not obj.cobertura_desde or not obj.cobertura_hasta
                or obj.cobertura_desde.year != obj.anio or obj.cobertura_hasta.year != obj.anio
                or not obj.cobertura_desde <= obj.cobertura_hasta <= hoy
                or obj.estado not in {"APROBADA", "PENDIENTE_PAGO", "PAGADA"} or not obj.aprobado_por_id
                or not obj.aprobado_en or obj.total_base != obj.base_devengada + obj.base_inicial
                or obj.base_proyectada or obj.duodecima + obj.mejora_acordada != obj.total_reconocido
                or obj.total_reconocido != obj.monto):
            errores.append("Seleccione un cálculo aprobado, definitivo, conciliable y sin proyecciones.")
        valores.update(
            anio_referencia=obj.anio, referencia_calculo_navidad=f"R-{obj.pk} · {obj.regla_version}",
            fecha_corte_navidad=fecha(obj.cobertura_hasta),
            periodo_salarial_considerado=f"{fecha(obj.cobertura_desde)} – {fecha(obj.cobertura_hasta)}",
            moneda_calculo="RD$", base_ordinaria_acumulada=importe(obj.total_base),
            tabla_navidad_legal_y_gratificacion=(
                f"Duodécima: RD$ {importe(obj.duodecima)}\nMejora acordada: RD$ {importe(obj.mejora_acordada)}"
                f"\nTotal reconocido: RD$ {importe(obj.total_reconocido)}"),
            detalle_retenciones_deducciones_verificadas="Pendientes de conciliación. No se certifica un neto.",
            fecha_corte_conciliacion="pendiente de conciliación",
            bloque_pagos_navidad_conciliados="Pendiente de conciliación. Esta constancia no acredita pagos.",
        )
    return valores
