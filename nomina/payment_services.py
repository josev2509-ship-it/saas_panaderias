import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from catalogos.models import MonedaEmpresa
from contabilidad.api import ConfiguracionContableError, contabilizar, contabilizar_pago_nomina
from contabilidad.models import AsientoContable, CuentaContable, ReglaContabilizacion
from contabilidad.services import revertir_asiento
from documentos.models import Documento, TipoDocumento
from documentos.services import crear_documento_asociado
from tesoreria.api import registrar_egreso, revertir_egreso
from tesoreria.models import Caja, ConciliacionBancaria, CuentaBancariaEmpresa, LineaConciliacion, LineaExtractoBancario, MovimientoTesoreria
from tesoreria.services import conciliar_linea, desconciliar_linea

from .cortes import cortes_regalia, validar_cobertura
from .documents import payment_receipt_pdf, payslip_pdf
from .models import (
    AplicacionMovimientoPagoNomina,
    DetalleNominaEmpleado,
    HistorialPagoNomina,
    ObligacionPagoNomina,
    PagoNomina,
    ReciboNomina,
    RegaliaPascual,
)


CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def money(value):
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


def _require(context, permission):
    if not context.usuario or not context.usuario.has_perm(permission):
        raise PermissionDenied(f"Se requiere {permission}.")


def _base_currency(empresa):
    currency = MonedaEmpresa.objects.filter(empresa=empresa, activa=True, es_base=True).first()
    if not currency:
        raise ValidationError("La empresa no tiene una moneda base activa.")
    return currency


def _payload_hash(payload):
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _sync_obligation_state(obligation):
    balance = money(obligation.saldo_pendiente)
    if obligation.importe_reconocido == ZERO and obligation.importe_pagado == ZERO:
        obligation.estado = "SIN_DESEMBOLSO"
        obligation.incidencia = "El neto aprobado es cero; no corresponde crear un desembolso al empleado."
    elif balance < ZERO:
        obligation.estado = "EXCESO"
        obligation.incidencia = "Los pagos efectivos exceden el importe reconocido; requiere ajuste documentado."
    elif balance == ZERO:
        obligation.estado = "PAGADA"
        obligation.incidencia = ""
    elif obligation.importe_pagado > ZERO:
        obligation.estado = "PARCIAL"
        obligation.incidencia = ""
    else:
        obligation.estado = "PENDIENTE"
        obligation.incidencia = ""


@transaction.atomic
def ensure_payroll_obligation(*, context, detail):
    _require(context, "nomina.view_obligacionpagonomina")
    detail = DetalleNominaEmpleado.objects.select_for_update(of=("self",)).select_related(
        "nomina__periodo", "empleado"
    ).get(pk=detail.pk, nomina__empresa=context.empresa)
    if detail.nomina.estado not in {"APROBADA", "CERRADA", "PAGADA"}:
        raise ValidationError("La nómina debe estar aprobada antes de reconocer una obligación de pago.")
    if money(detail.neto) < ZERO:
        raise ValidationError(
            "El neto aprobado es negativo y requiere un tratamiento documentado; no se convierte en pago ni préstamo."
        )
    currency = _base_currency(context.empresa)
    defaults = {
        "empresa": context.empresa,
        "empleado": detail.empleado,
        "origen_tipo": "NOMINA",
        "moneda": currency,
        "importe_reconocido": money(detail.neto),
        "snapshot": {
            "origen": "NOMINA",
            "nomina_id": detail.nomina_id,
            "detalle_id": detail.pk,
            "numero": detail.nomina.numero,
            "estado_aprobado": detail.nomina.estado,
            "empleado_id": detail.empleado_id,
            "bruto": str(money(detail.ingresos)),
            "deducciones": str(money(detail.deducciones)),
            "neto": str(money(detail.neto)),
            "aportes_patronales": str(money(detail.aportes)),
            "periodo": {
                "desde": detail.nomina.periodo.desde.isoformat(),
                "hasta": detail.nomina.periodo.hasta.isoformat(),
            },
        },
    }
    obligation, created = ObligacionPagoNomina.objects.get_or_create(
        detalle_nomina=detail, defaults=defaults
    )
    if created and detail.nomina.estado == "PAGADA":
        obligation.importe_pagado = obligation.importe_reconocido
        obligation.estado = "BLOQUEADA"
        obligation.incidencia = (
            "Histórico marcado pagado sin aplicaciones detalladas; requiere conciliación documental antes de nuevos pagos."
        )
        obligation.save(update_fields=("importe_pagado", "estado", "incidencia"))
    elif not created and obligation.empresa_id != context.empresa.pk:
        raise ValidationError("La obligación pertenece a otra empresa.")
    elif detail.nomina.estado != "PAGADA" and obligation.estado != "BLOQUEADA":
        _sync_obligation_state(obligation)
        obligation.save(update_fields=("estado", "incidencia"))
    return obligation


@transaction.atomic
def ensure_regalia_obligation(*, context, regalia):
    _require(context, "nomina.view_obligacionpagonomina")
    regalia = RegaliaPascual.objects.select_for_update().select_related("empleado").get(
        pk=regalia.pk, empresa=context.empresa
    )
    if regalia.estado not in {"APROBADA", "PENDIENTE_PAGO", "PAGADA"}:
        raise ValidationError("La regalía debe estar aprobada antes de reconocer su obligación de pago.")
    currency = _base_currency(context.empresa)
    defaults = {
        "empresa": context.empresa,
        "empleado": regalia.empleado,
        "origen_tipo": "REGALIA",
        "moneda": currency,
        "importe_reconocido": money(regalia.total_reconocido),
        "importe_pagado": money(regalia.total_pagado),
        "snapshot": {
            "origen": "REGALIA",
            "regalia_id": regalia.pk,
            "empleado_id": regalia.empleado_id,
            "anio": regalia.anio,
            "regla_version": regalia.regla_version,
            "total_base": str(money(regalia.total_base)),
            "total_reconocido": str(money(regalia.total_reconocido)),
            "fuentes": list(regalia.fuentes_detalle.values_list("clave_fuente", flat=True)),
        },
    }
    obligation, created = ObligacionPagoNomina.objects.get_or_create(regalia=regalia, defaults=defaults)
    if not created and obligation.empresa_id != context.empresa.pk:
        raise ValidationError("La obligación pertenece a otra empresa.")
    if created and (regalia.estado == "PAGADA" or regalia.total_pagado):
        # No inventar aplicaciones para históricos pagados, ni liberar el faltante
        # hasta que se haya documentado su correspondencia.
        if not regalia.total_pagado:
            obligation.importe_pagado = obligation.importe_reconocido
        obligation.estado = "BLOQUEADA"
        obligation.incidencia = (
            "Histórico marcado pagado sin aplicaciones detalladas; requiere conciliación documental antes de nuevos pagos."
        )
        obligation.save(update_fields=("importe_pagado", "estado", "incidencia"))
    elif obligation.estado != "BLOQUEADA":
        _sync_obligation_state(obligation)
        obligation.save(update_fields=("estado", "incidencia"))
    return obligation


def _active_rule(context, event):
    rules = ReglaContabilizacion.objects.filter(
        empresa=context.empresa, evento=event, activa=True
    ).order_by("-version")
    if not rules.exists():
        raise ConfiguracionContableError(f"No existe regla contable activa para {event}.")
    version = rules.first().version
    candidates = list(rules.filter(version=version)[:2])
    if len(candidates) != 1:
        raise ConfiguracionContableError(f"La regla contable para {event} es ambigua.")
    return candidates[0]


def _rule_accounts(context, event, keys):
    config = _active_rule(context, event).configuracion
    try:
        return {
            key: CuentaContable.objects.get(
                empresa=context.empresa, codigo=config[key], activa=True, acepta_movimientos=True
            )
            for key in keys
        }
    except (KeyError, CuentaContable.DoesNotExist) as exc:
        raise ConfiguracionContableError(f"Configuración contable incompleta para {event}.") from exc


@transaction.atomic
def recognize_obligation(*, context, obligation):
    _require(context, "nomina.reconocer_obligacion_pago")
    obligation = ObligacionPagoNomina.objects.select_related(
        "detalle_nomina__nomina__periodo", "regalia", "empleado", "moneda"
    ).select_for_update(of=("self",)).get(
        pk=obligation.pk,
        empresa=context.empresa,
    )
    if obligation.estado in {"BLOQUEADA", "EXCESO"}:
        raise ValidationError(obligation.incidencia or "La obligación está bloqueada.")
    if obligation.estado == "REVERSADA":
        raise ValidationError("Devengo revertido; no se permite reconocerlo nuevamente.")
    if obligation.reconocida_en or obligation.asiento_reconocimiento_id:
        return obligation
    try:
        if obligation.origen_tipo == "NOMINA":
            detail = obligation.detalle_nomina
            if (detail.nomina.empresa_id != context.empresa.pk or detail.empleado_id != obligation.empleado_id
                    or detail.empleado.empresa_id != context.empresa.pk or detail.nomina.requiere_revision
                    or detail.nomina.estado not in {"APROBADA", "CERRADA"}):
                raise ValidationError("El detalle ya no corresponde a la nómina aprobada de esta empresa.")
            accounts = _rule_accounts(
                context,
                "NOMINA_RECONOCIMIENTO",
                ("gasto_salarios", "gasto_aportes", "pasivo_neto", "pasivo_deducciones", "pasivo_aportes"),
            )
            gross, deductions = money(detail.ingresos), money(detail.deducciones)
            net, contributions = money(detail.neto), money(detail.aportes)
            if gross - deductions != net or net != obligation.importe_reconocido:
                raise ValidationError("El bruto, las deducciones y el neto aprobado no concilian.")
            lines = [
                {"cuenta": accounts["gasto_salarios"], "debito": gross},
            ]
            if net:
                lines.append({"cuenta": accounts["pasivo_neto"], "credito": net})
            if deductions:
                config = _active_rule(context, "NOMINA_RECONOCIMIENTO").configuracion
                concept_map = config.get("pasivos_conceptos") or {}
                grouped = {}
                mapped_total = ZERO
                for item in detail.lineas.filter(concepto__tipo="DEDUCCION").select_related("concepto"):
                    account_code = concept_map.get(item.concepto.codigo)
                    if not account_code:
                        account = accounts["pasivo_deducciones"]
                    else:
                        try:
                            account = CuentaContable.objects.get(
                                empresa=context.empresa, codigo=account_code,
                                activa=True, acepta_movimientos=True,
                            )
                        except CuentaContable.DoesNotExist as exc:
                            raise ConfiguracionContableError(
                                f"No existe la cuenta configurada para {item.concepto.codigo}."
                            ) from exc
                    grouped[account.pk] = {
                        "cuenta": account,
                        "credito": money(grouped.get(account.pk, {}).get("credito", ZERO) + item.monto),
                        "descripcion": f"Deducciones · {item.concepto.codigo}",
                    }
                    mapped_total = money(mapped_total + item.monto)
                if mapped_total not in {ZERO, deductions}:
                    raise ValidationError(
                        "Las líneas de deducción no concilian con el total aprobado."
                    )
                lines.extend(grouped.values() if grouped else [
                    {"cuenta": accounts["pasivo_deducciones"], "credito": deductions}
                ])
            if contributions:
                lines.extend((
                    {"cuenta": accounts["gasto_aportes"], "debito": contributions},
                    {"cuenta": accounts["pasivo_aportes"], "credito": contributions},
                ))
            entry = contabilizar(
                context=context,
                origen_tipo="NOMINA_RECONOCIMIENTO",
                origen_id=obligation.pk,
                concepto=f"Reconocimiento {detail.nomina.numero} · {detail.empleado.codigo}",
                lineas=lines,
                fecha=detail.nomina.periodo.hasta,
                moneda=obligation.moneda,
            )
            obligation.diferencia_reconocida = money(gross + contributions)
        else:
            regalia = obligation.regalia
            if (regalia.empresa_id != context.empresa.pk or regalia.empleado_id != obligation.empleado_id
                    or regalia.empleado.empresa_id != context.empresa.pk or regalia.requiere_revision
                    or regalia.estado not in {"APROBADA", "PENDIENTE_PAGO"}
                    or money(regalia.total_reconocido) != obligation.importe_reconocido):
                raise ValidationError("La regalía aprobada no corresponde a esta obligación.")
            accounts = _rule_accounts(
                context, "REGALIA_RECONOCIMIENTO", ("gasto_regalia", "pasivo_regalia")
            )
            # El total del asiento no identifica por sí solo el pasivo disponible.
            from contabilidad.models import LineaAsientoContable
            lines_provision = LineaAsientoContable.objects.select_related("asiento").select_for_update(
                of=("asiento",)
            ).filter(
                asiento__empresa=context.empresa, asiento__moneda=obligation.moneda,
                asiento__estado="CONTABILIZADO", asiento__origen_tipo="PROVISION_REGALIA",
                asiento__origen_id=f"{regalia.empleado_id}:{regalia.anio}", cuenta=accounts["pasivo_regalia"],
            )
            provision = money(sum((i.credito - i.debito for i in lines_provision), ZERO))
            difference = money(obligation.importe_reconocido - provision)
            obligation.provision_reconocida = provision
            obligation.diferencia_reconocida = difference
            if difference == ZERO:
                obligation.reconocida_por = context.usuario
                obligation.reconocida_en = timezone.now()
                obligation.incidencia = ""
                obligation.save(update_fields=(
                    "provision_reconocida", "diferencia_reconocida", "reconocida_por",
                    "reconocida_en", "incidencia",
                ))
                registrar_evento(
                    empresa=context.empresa, usuario=context.usuario, request=context.request,
                    objeto=obligation, modulo="nomina", accion=EventoAuditoria.Accion.CREAR,
                    descripcion="Obligación de regalía conciliada con su provisión existente.",
                    datos_nuevos={"provision": str(provision), "diferencia": "0.00"},
                )
                return obligation
            lines = (
                [
                    {"cuenta": accounts["gasto_regalia"], "debito": difference},
                    {"cuenta": accounts["pasivo_regalia"], "credito": difference},
                ]
                if difference > ZERO else
                [
                    {"cuenta": accounts["pasivo_regalia"], "debito": abs(difference)},
                    {"cuenta": accounts["gasto_regalia"], "credito": abs(difference)},
                ]
            )
            entry = contabilizar(
                context=context,
                origen_tipo="REGALIA_RECONOCIMIENTO",
                origen_id=obligation.pk,
                concepto=f"Reconocimiento regalía {regalia.anio} · {regalia.empleado.codigo}",
                lineas=lines,
                fecha=timezone.localtime(regalia.aprobado_en).date() if regalia.aprobado_en else timezone.localdate(),
                moneda=obligation.moneda,
            )
    except (ConfiguracionContableError, ValidationError) as error:
        obligation.incidencia = "; ".join(error.messages)
        obligation.save(update_fields=("incidencia",))
        return obligation
    obligation.asiento_reconocimiento_id = entry.pk
    obligation.reconocida_por = context.usuario
    obligation.reconocida_en = timezone.now()
    obligation.incidencia = ""
    obligation.save(update_fields=(
        "asiento_reconocimiento_id", "provision_reconocida", "diferencia_reconocida",
        "reconocida_por", "reconocida_en", "incidencia",
    ))
    registrar_evento(
        empresa=context.empresa, usuario=context.usuario, request=context.request,
        objeto=obligation, modulo="nomina", accion=EventoAuditoria.Accion.CREAR,
        descripcion="Obligación de nómina reconocida contablemente.",
        datos_nuevos={"asiento_id": entry.pk, "origen": obligation.origen_tipo},
    )
    return obligation


def _movement_currency(movement):
    source = movement.cuenta or movement.caja
    return source.moneda if source else None


@transaction.atomic
def adjust_annual_entitlement(*, context, obligation, amount, date, reason, reference, expected):
    """Rectificar el pasivo sin editar el cálculo original ni simular un desembolso."""
    _require(context, "nomina.change_regaliapascual")
    _require(context, "nomina.reconocer_obligacion_pago")
    _require(context, "contabilidad.contabilizar_asiento")
    obligation = ObligacionPagoNomina.objects.select_for_update().get(
        pk=obligation.pk, empresa=context.empresa, origen_tipo="REGALIA",
    )
    annual = RegaliaPascual.objects.select_for_update().get(
        pk=obligation.regalia_id, empresa=context.empresa, empleado=obligation.empleado,
    )
    amount, expected = money(amount), money(expected)
    reason, reference = reason.strip(), reference.strip()
    if obligation.constancias_fiscales.exists():
        raise ValidationError("Revise primero el expediente fiscal; no se ajusta un ISR documentado.")
    if amount < ZERO or not reference or len(reference) > 40 or not 5 <= len(reason) <= 100:
        raise ValidationError("Indique el nuevo derecho, una referencia y un motivo documentado.")
    paid = money(obligation.pagos.filter(estado="EFECTIVO").aggregate(total=Sum("monto"))["total"])
    if (not obligation.reconocida_en or obligation.estado == "BLOQUEADA"
            or annual.estado not in {"PAGADA", "PENDIENTE_PAGO"} or annual.requiere_revision
            or annual.total_pagado != obligation.importe_pagado
            or "total_reconocido" not in obligation.snapshot
            or annual.total_reconocido != money(obligation.snapshot["total_reconocido"])
            or paid != obligation.importe_pagado):
        raise ValidationError("Revise el derecho aprobado y sus aplicaciones antes de ajustarlo.")
    origin = _payload_hash([context.empresa.pk, obligation.pk, reference])[:48]
    concept = f"Ajuste regalía {annual.anio} #{annual.pk} ({reference}): {expected} → {amount}. {reason}"
    previous = AsientoContable.objects.filter(
        empresa=context.empresa, origen_tipo="AJUSTE_REGALIA", origen_id=origin,
    ).first()
    if previous:
        if previous.estado != "CONTABILIZADO" or previous.concepto != concept or previous.fecha != date:
            raise ValidationError("La referencia ya fue utilizada para otro ajuste.")
        return obligation
    if obligation.importe_reconocido != expected or expected == amount:
        raise ValidationError("El importe debe cambiar y partir del saldo reconocido vigente. Actualice la página.")
    accounts = _rule_accounts(context, "REGALIA_RECONOCIMIENTO", ("gasto_regalia", "pasivo_regalia"))
    debit, credit = accounts["gasto_regalia"], accounts["pasivo_regalia"]
    if amount < expected:
        debit, credit = credit, debit
    delta = abs(amount - expected)
    entry = contabilizar(
        context=context, origen_tipo="AJUSTE_REGALIA", origen_id=origin, concepto=concept,
        lineas=[{"cuenta": debit, "debito": delta}, {"cuenta": credit, "credito": delta}],
        fecha=date, moneda=obligation.moneda,
    )
    obligation.importe_reconocido = amount
    _sync_obligation_state(obligation)
    obligation.save(update_fields=("importe_reconocido", "estado", "incidencia"))
    annual.estado = "PAGADA" if obligation.saldo_pendiente <= ZERO else "PENDIENTE_PAGO"
    annual.save(update_fields=("estado",))
    registrar_evento(
        empresa=context.empresa, usuario=context.usuario, request=context.request, objeto=obligation,
        modulo="nomina", accion=EventoAuditoria.Accion.EDITAR, descripcion=concept,
        datos_anteriores={"importe": str(expected)},
        datos_nuevos={"importe": str(amount), "asiento": entry.pk, "referencia": reference, "fecha": str(date)},
    )
    return obligation


@transaction.atomic
def register_payment(
    *, context, obligation, amount, date, method, idempotency_key, reference="",
    account=None, cash=None, existing_movement=None, support=None,
):
    permission = "nomina.asociar_pago_nomina" if existing_movement else "nomina.registrar_pago_nomina"
    _require(context, permission)
    amount = money(amount)
    if amount <= ZERO:
        raise ValidationError("El importe del pago debe ser positivo.")
    if not idempotency_key:
        raise ValidationError("La clave de operación es obligatoria.")
    if existing_movement:
        if account or cash:
            raise ValidationError("No mezcle un egreso existente con una nueva salida.")
        method = "MOVIMIENTO_EXISTENTE"
    elif method not in {"TRANSFERENCIA", "CHEQUE", "EFECTIVO"} or (method == "EFECTIVO") != bool(cash):
        raise ValidationError("El método debe corresponder a la caja o cuenta utilizada.")
    # Mismo orden de bloqueo: corrida → obligación → detalle. También protege la transición de estado.
    from .models import Nomina
    Nomina.objects.select_for_update(of=("self",)).filter(
        empresa=context.empresa, detalles__obligacion_pago__pk=obligation.pk
    ).first()
    obligation = ObligacionPagoNomina.objects.select_related(
        "moneda", "regalia", "detalle_nomina__nomina"
    ).select_for_update(of=("self",)).get(
        pk=obligation.pk,
        empresa=context.empresa,
    )
    payload = {
        "obligacion_id": obligation.pk,
        "origen": obligation.origen_tipo,
        "importe": str(amount),
        "fecha": date.isoformat(),
        "metodo": method,
        "cuenta_id": getattr(account, "pk", None),
        "caja_id": getattr(cash, "pk", None),
        "movimiento_id": getattr(existing_movement, "pk", None),
        "referencia": reference,
    }
    digest = _payload_hash(payload)
    previous = PagoNomina.objects.filter(
        empresa=context.empresa, clave_idempotencia=idempotency_key
    ).first()
    if previous:
        if previous.contenido_hash != digest:
            raise ValidationError("La clave idempotente fue reutilizada con un contenido diferente.")
        return previous
    if obligation.estado in {"BLOQUEADA", "REVERSADA"}:
        raise ValidationError(obligation.incidencia or "La obligación está bloqueada.")
    if obligation.estado == "EXCESO":
        raise ValidationError(obligation.incidencia or "Se requiere un ajuste documentado.")
    if obligation.detalle_nomina_id:
        detail = DetalleNominaEmpleado.objects.select_for_update(of=("self",)).select_related("nomina").get(
            pk=obligation.detalle_nomina_id, nomina__empresa=context.empresa,
            empleado=obligation.empleado, empleado__empresa=context.empresa,
        )
        payroll = detail.nomina
        if payroll.estado not in {"APROBADA", "CERRADA"} or payroll.requiere_revision:
            raise ValidationError("La nómina ya no está aprobada o requiere revisión.")
        for field, key in (("neto", "neto"), ("ingresos", "bruto"), ("deducciones", "deducciones"),
                           ("aportes", "aportes_patronales")):
            if money(getattr(detail, field)) != money(obligation.snapshot.get(key)):
                raise ValidationError("El neto aprobado o sus componentes cambiaron. Se requiere un ajuste documentado.")
    elif obligation.regalia_id:
        regalia = RegaliaPascual.objects.select_for_update().get(
            pk=obligation.regalia_id, empresa=context.empresa, empleado=obligation.empleado
        )
        if (regalia.estado != "PENDIENTE_PAGO" or regalia.requiere_revision
                or money(regalia.total_reconocido) != money(obligation.snapshot.get("total_reconocido", obligation.importe_reconocido))
                or money(regalia.total_pagado) != obligation.importe_pagado):
            raise ValidationError("La regalía cambió o no está pendiente de pago; revise el derecho aprobado.")
    if not obligation.reconocida_en:
        raise ValidationError(
            obligation.incidencia
            or "La obligación debe reconocerse contablemente antes de registrar pagos."
        )
    effective = money(
        obligation.pagos.filter(estado="EFECTIVO").aggregate(total=Sum("monto"))["total"]
    )
    if effective != money(obligation.importe_pagado):
        raise ValidationError("El saldo interno de pagos no concilia; requiere revisión antes de continuar.")
    from .fiscal import comprobar_pago
    comprobar_pago(obligation, date)
    balance = money(obligation.saldo_pendiente)
    if amount > balance:
        raise ValidationError("El pago excede el saldo pendiente.")
    if existing_movement:
        existing_movement = MovimientoTesoreria.objects.select_for_update(of=("self",)).select_related(
            "cuenta__moneda", "caja__moneda"
        ).get(pk=existing_movement.pk, empresa=context.empresa, tipo="EGRESO")
        if (existing_movement.referencia.startswith(("PAGO_NOMINA:", "REMESA_NOMINA:"))
                or hasattr(existing_movement, "remesa_nomina")
                or existing_movement.aplicaciones_pago_nomina.filter(origen="GENERADO").exists()
                or MovimientoTesoreria.objects.filter(
                    empresa=context.empresa, referencia=f"REVERSO_EGRESO:{existing_movement.referencia}"
                ).exists()):
            raise ValidationError("No se puede reaplicar un egreso de nómina generado o revertido.")
        if existing_movement.fecha != date:
            raise ValidationError("La fecha efectiva debe coincidir con la del egreso existente.")
        source = existing_movement.cuenta or existing_movement.caja
        if (not source or source.empresa_id != context.empresa.pk
                or bool(existing_movement.cuenta_id) == bool(existing_movement.caja_id)):
            raise ValidationError("El origen del egreso no pertenece inequívocamente a la empresa.")
        if _movement_currency(existing_movement) != obligation.moneda:
            raise ValidationError("El movimiento de tesorería usa otra moneda.")
        applied = money(
            existing_movement.aplicaciones_pago_nomina.filter(
                pago__estado="EFECTIVO"
            ).aggregate(total=Sum("monto"))["total"]
        )
        if amount > money(existing_movement.monto - applied):
            raise ValidationError("El movimiento no tiene importe libre suficiente.")
        account, cash = existing_movement.cuenta, existing_movement.caja
        method = "MOVIMIENTO_EXISTENTE"
    else:
        if bool(account) == bool(cash):
            raise ValidationError("Seleccione exactamente una cuenta bancaria o caja.")
        # El formulario pudo cargarse antes de una baja o cambio de moneda.
        # Validar bajo bloqueo antes de crear el pago; un reintento ya resuelto
        # no vuelve a consumir ni a validar el instrumento histórico.
        if account:
            account = CuentaBancariaEmpresa.objects.select_for_update().filter(
                pk=account.pk, empresa=context.empresa, activa=True, moneda=obligation.moneda,
            ).first()
            if account is None:
                raise ValidationError("La cuenta bancaria no pertenece a la empresa y moneda de la obligación o no está activa.")
        else:
            cash = Caja.objects.select_for_update().filter(
                pk=cash.pk, empresa=context.empresa, moneda=obligation.moneda,
            ).first()
            if cash is None:
                raise ValidationError("La caja no pertenece a la empresa y moneda de la obligación.")
    if obligation.regalia_id:
        validar_cobertura(obligation, date, amount)
    payment = PagoNomina.objects.create(
        empresa=context.empresa, obligacion=obligation, monto=amount, fecha=date,
        moneda=obligation.moneda, metodo=method, cuenta=account, caja=cash,
        movimiento_tesoreria=existing_movement, referencia=reference,
        soporte=support, clave_idempotencia=idempotency_key, contenido_hash=digest,
        registrado_por=context.usuario, snapshot=payload,
    )
    if existing_movement:
        movement = existing_movement
        movement_origin = "EXISTENTE"
    else:
        dto = registrar_egreso(
            context=context, origen_tipo="PAGO_NOMINA", origen_id=payment.pk,
            fecha=date, monto=amount, referencia=reference,
            cuenta_id=getattr(account, "pk", None), caja_id=getattr(cash, "pk", None),
        )
        movement = MovimientoTesoreria.objects.get(pk=dto.id, empresa=context.empresa)
        payment.movimiento_tesoreria = movement
        payment.save(update_fields=("movimiento_tesoreria",))
        movement_origin = "GENERADO"
    AplicacionMovimientoPagoNomina.objects.create(
        pago=payment, movimiento=movement, monto=amount, origen=movement_origin
    )
    prior_entry = AsientoContable.objects.filter(
        empresa=context.empresa,
        origen_tipo="MOVIMIENTO_TESORERIA",
        origen_id=str(movement.pk),
        estado="CONTABILIZADO",
    ).first()
    if prior_entry:
        if (prior_entry.moneda_id != obligation.moneda_id or prior_entry.total_debito != movement.monto
                or prior_entry.total_credito != movement.monto):
            raise ValidationError("El asiento previo no concilia con el egreso.")
        if obligation.regalia_id:
            liability = _rule_accounts(context, "REGALIA_RECONOCIMIENTO", ("pasivo_regalia",))["pasivo_regalia"]
        else:
            # La primera partida acreedora del devengo corresponde al neto, antes de
            # retenciones y aportes. No sustituir la cuenta histórica por la regla de hoy.
            accrual = AsientoContable.objects.select_for_update(of=("self",)).filter(
                pk=obligation.asiento_reconocimiento_id, empresa=context.empresa,
                moneda=obligation.moneda, estado="CONTABILIZADO",
                origen_tipo="NOMINA_RECONOCIMIENTO", origen_id=str(obligation.pk),
            ).first()
            credits = list(accrual.lineas.select_related("cuenta__plan").filter(
                credito__gt=ZERO
            ).order_by("pk")) if accrual else []
            if (not credits or credits[0].credito != obligation.importe_reconocido
                    or credits[0].debito or credits[0].cuenta.empresa_id != context.empresa.pk
                    or credits[0].cuenta.plan.empresa_id != context.empresa.pk
                    or credits[0].cuenta.tipo != "PASIVO" or credits[0].cuenta.naturaleza != "CREDITO"
                    or sum(row.cuenta_id == credits[0].cuenta_id for row in credits) != 1):
                raise ValidationError("No se identifica el pasivo del neto reconocido.")
            liability = credits[0].cuenta
        applied_debit = sum((i.debito - i.credito for i in prior_entry.lineas.filter(
            cuenta=liability
        )), ZERO)
        if applied + amount > applied_debit:
            if obligation.regalia_id:
                raise ValidationError("El egreso previo no aplicó el importe al pasivo de regalía.")
            raise ValidationError("El egreso no cancela el pasivo del neto de nómina por el importe acumulado.")
        if (prior_entry.diario.empresa_id != context.empresa.pk or prior_entry.periodo.empresa_id != context.empresa.pk
                or prior_entry.periodo.estado != "ABIERTO"):
            raise ValidationError("El período de origen no permite aplicaciones.")
        if prior_entry.fecha != movement.fecha:
            raise ValidationError("La fecha del asiento no concilia con el egreso.")
        payment.asiento_pago_id = prior_entry.pk
    else:
        if existing_movement:
            raise ValidationError("Falta el asiento previo del egreso. Revise Tesorería antes de asociarlo.")
        accounting = contabilizar_pago_nomina(context=context, pago=payment)
        payment.asiento_pago_id = accounting.asiento_id
    payment.save(update_fields=("asiento_pago_id",))
    obligation.importe_pagado = money(effective + amount)
    _sync_obligation_state(obligation)
    obligation.save(update_fields=("importe_pagado", "estado", "incidencia"))
    if obligation.regalia_id:
        regalia = RegaliaPascual.objects.select_for_update().get(pk=obligation.regalia_id)
        regalia.total_pagado = obligation.importe_pagado
        regalia.estado = "PAGADA" if obligation.estado == "PAGADA" else "PENDIENTE_PAGO"
        regalia.save(update_fields=("total_pagado", "estado"))
    HistorialPagoNomina.objects.create(
        pago=payment, evento="REGISTRADO", usuario=context.usuario,
        datos={
            "movimiento_id": movement.pk, "asiento_id": payment.asiento_pago_id,
            "reconocido": str(obligation.importe_reconocido),
            "saldo_despues": str(money(obligation.saldo_pendiente)),
            "fiscal": {k:obligation.snapshot[k] for k in ("retencion_documentada","periodo_isr","base_adicional","exento")
                       if k in obligation.snapshot},
        },
    )
    registrar_evento(
        empresa=context.empresa, usuario=context.usuario, request=context.request,
        objeto=payment, modulo="nomina", accion=EventoAuditoria.Accion.CREAR,
        descripcion="Pago de nómina registrado.",
        datos_nuevos={"obligacion_id": obligation.pk, "monto": str(amount), "movimiento_id": movement.pk},
    )
    return payment


@transaction.atomic
def reverse_payment(*, context, payment, reason):
    _require(context, "nomina.revertir_pago_nomina")
    if not reason.strip():
        raise ValidationError("El motivo de reversión es obligatorio.")
    # Orden único obligación → pago, también en la operación integral.
    oid = PagoNomina.objects.values_list("obligacion_id", flat=True).get(pk=payment.pk, empresa=context.empresa)
    obligation = ObligacionPagoNomina.objects.select_for_update().get(
        pk=oid, empresa=context.empresa
    )
    payment = PagoNomina.objects.select_for_update(of=("self",)).select_related(
        "obligacion__regalia", "movimiento_tesoreria"
    ).get(pk=payment.pk, obligacion=obligation, empresa=context.empresa)
    if payment.estado == "REVERSADO":
        return payment
    movement = MovimientoTesoreria.objects.select_for_update().get(
        pk=payment.movimiento_tesoreria_id, empresa=context.empresa
    )
    reversal_date = timezone.localdate()
    if reversal_date < payment.fecha:
        raise ValidationError("No puede revertir antes de la fecha del pago.")
    if movement.conciliado:
        raise ValidationError("Debe deshacer la conciliación antes de revertir el pago.")
    application = payment.aplicacion_movimiento
    if application.origen == "GENERADO":
        # Leer el saldo después de tomar el bloqueo, no antes de esperar a otro egreso.
        source = movement.cuenta or movement.caja
        type(source).objects.select_for_update().get(pk=source.pk, empresa=context.empresa)
        dto = revertir_egreso(
            context=context, origen_tipo="PAGO_NOMINA", origen_id=payment.pk, motivo=reason,
            fecha_reversion=reversal_date,
        )
        payment.movimiento_reverso = MovimientoTesoreria.objects.get(pk=dto.id)
    if payment.asiento_pago_id:
        entry = AsientoContable.objects.select_for_update().select_related("periodo").get(
            pk=payment.asiento_pago_id, empresa=context.empresa
        )
        if entry.periodo.estado != "ABIERTO" or entry.estado != "CONTABILIZADO":
            raise ValidationError("Solo se desvinculan pagos con asiento vigente en período abierto.")
        if entry.origen_tipo in {"PAGO_NOMINA", "PAGO_REGALIA"} and entry.origen_id == str(payment.pk):
            reversed_entry = revertir_asiento(context=context, asiento=entry, motivo=reason)
            if reversed_entry.fecha != reversal_date:
                raise ValidationError("La fecha de reversión no coincide con la contrapartida contable.")
            payment.asiento_reverso_id = reversed_entry.pk
    obligation.importe_pagado = money(obligation.importe_pagado - payment.monto)
    _sync_obligation_state(obligation)
    obligation.save(update_fields=("importe_pagado", "estado", "incidencia"))
    payment.estado = "REVERSADO"
    payment.reversado_por = context.usuario
    payment.reversado_en = timezone.now()
    payment.motivo_reversion = reason
    payment.save(update_fields=(
        "estado", "reversado_por", "reversado_en", "motivo_reversion",
        "movimiento_reverso", "asiento_reverso_id",
    ))
    if obligation.regalia_id:
        regalia = RegaliaPascual.objects.select_for_update().get(pk=obligation.regalia_id)
        regalia.total_pagado = obligation.importe_pagado
        regalia.estado = "PAGADA" if obligation.saldo_pendiente <= ZERO else "PENDIENTE_PAGO"
        regalia.save(update_fields=("total_pagado", "estado"))
    HistorialPagoNomina.objects.create(
        pago=payment, evento="REVERSADO", usuario=context.usuario, motivo=reason,
        datos={"movimiento_reverso_id": payment.movimiento_reverso_id,
               "asiento_reverso_id": payment.asiento_reverso_id},
    )
    registrar_evento(
        empresa=context.empresa, usuario=context.usuario, request=context.request,
        objeto=payment, modulo="nomina", accion=EventoAuditoria.Accion.OTRO,
        descripcion="Pago de nómina revertido.",
        datos_nuevos={"motivo": reason, "obligacion_id": obligation.pk},
    )
    return payment


@transaction.atomic
def reconcile_payment(*, context, payment, reconciliation, statement_line_id):
    _require(context, "nomina.conciliar_pago_nomina")
    payment = PagoNomina.objects.select_for_update(of=("self",)).select_related("movimiento_tesoreria").get(
        pk=payment.pk, empresa=context.empresa, estado="EFECTIVO"
    )
    if not payment.movimiento_tesoreria_id:
        raise ValidationError("El pago no tiene movimiento de tesorería.")
    movement = MovimientoTesoreria.objects.select_for_update().get(
        pk=payment.movimiento_tesoreria_id, empresa=context.empresa
    )
    if movement.conciliado:
        if movement.lineas_extracto.filter(pk=statement_line_id, estado="CONCILIADA").exists() and (
            reconciliation.empresa_id == context.empresa.pk
            and reconciliation.lineas.filter(movimiento=movement).exists()
        ):
            return payment
        raise ValidationError("El egreso ya está conciliado con otra evidencia.")
    bank = ConciliacionBancaria.objects.select_for_update().filter(
        pk=reconciliation.pk, empresa=context.empresa, cuenta_id=movement.cuenta_id, estado="BORRADOR"
    ).first()
    if not bank or not movement.cuenta_id or not LineaExtractoBancario.objects.select_for_update(of=("self",)).filter(
        pk=statement_line_id, importacion__empresa=context.empresa,
        importacion__cuenta_id=bank.cuenta_id, importacion__estado="CONFIRMADA",
        estado="PENDIENTE", monto=-movement.monto, fecha__range=(bank.desde, bank.hasta)
    ).exists():
        raise ValidationError("Seleccione un egreso confirmado de la cuenta, importe y período correspondientes.")
    conciliar_linea(
        context=context, conciliacion=reconciliation, linea_id=statement_line_id,
        movimiento_id=payment.movimiento_tesoreria_id, tipo="MANUAL",
    )
    HistorialPagoNomina.objects.create(
        pago=payment, evento="CONCILIADO", usuario=context.usuario,
        datos={"conciliacion_id": reconciliation.pk, "linea_extracto_id": statement_line_id},
    )
    return payment


@transaction.atomic
def unreconcile_payment(*, context, payment, statement_line_id, reason):
    _require(context, "nomina.conciliar_pago_nomina")
    payment = PagoNomina.objects.select_for_update().get(pk=payment.pk, empresa=context.empresa)
    if not reason.strip() or payment.estado != "EFECTIVO" or not payment.movimiento_tesoreria_id:
        raise ValidationError("Se requiere un pago efectivo y el motivo de desconciliación.")
    movement = MovimientoTesoreria.objects.select_for_update().get(
        pk=payment.movimiento_tesoreria_id, empresa=context.empresa
    )
    if not movement.conciliado or not movement.lineas_extracto.filter(
        pk=statement_line_id, estado="CONCILIADA", importacion__empresa=context.empresa,
        importacion__cuenta_id=movement.cuenta_id,
    ).exists():
        raise ValidationError("La línea no corresponde a la conciliación de este pago.")
    matches = list(LineaConciliacion.objects.filter(
        movimiento=movement, conciliacion__empresa=context.empresa
    ).values_list("conciliacion_id", flat=True))
    if len(matches) != 1 or not ConciliacionBancaria.objects.select_for_update().filter(
        pk=matches[0], empresa=context.empresa, cuenta_id=movement.cuenta_id, estado="BORRADOR"
    ).exists():
        raise ValidationError("La conciliación no es única o ya está cerrada.")
    desconciliar_linea(context=context, linea_id=statement_line_id, motivo=reason)
    HistorialPagoNomina.objects.create(
        pago=payment, evento="DESCONCILIADO", usuario=context.usuario, motivo=reason,
        datos={"linea_extracto_id": statement_line_id},
    )
    return payment


@transaction.atomic
def generate_payment_document(*, context, payment):
    _require(context, "nomina.generar_comprobante_pago_nomina")
    payment = PagoNomina.objects.select_for_update(of=("self",)).select_related(
        "obligacion__empleado", "obligacion__detalle_nomina__nomina", "obligacion__regalia"
    ).get(pk=payment.pk, empresa=context.empresa)
    if payment.documento_id:
        return Documento.objects.get(pk=payment.documento_id, empresa=context.empresa)
    if payment.estado != "EFECTIVO":
        raise ValidationError("No se puede emitir un comprobante original después de la reversión.")
    content = payment_receipt_pdf(payment)
    digest = hashlib.sha256(content).hexdigest()
    kind, _ = TipoDocumento.objects.get_or_create(
        empresa=context.empresa, codigo="NOMINA-PAGO",
        defaults={"nombre": "Comprobante privado de pago de nómina"},
    )
    document = crear_documento_asociado(
        empresa=context.empresa, objeto=payment, usuario=context.usuario, request=context.request,
        archivo=ContentFile(content, name=f"pago-nomina-{payment.pk}.pdf"),
        tipo_documento=kind, titulo=f"Comprobante de pago {payment.pk}",
        descripcion=f"Documento privado · hash SHA-256 {digest}",
        fecha_documento=payment.fecha, confidencial=True,
    )
    payment.documento_id = document.pk
    payment.documento_hash = digest
    payment.documento_generado_en = timezone.now()
    payment.save(update_fields=("documento_id", "documento_hash", "documento_generado_en"))
    HistorialPagoNomina.objects.create(
        pago=payment, evento="DOCUMENTO_GENERADO", usuario=context.usuario,
        datos={"documento_id": document.pk, "sha256": digest},
    )
    return document


@transaction.atomic
def archive_approved_payslip(*, context, detail):
    _require(context, "nomina.change_nomina")
    detail = DetalleNominaEmpleado.objects.select_for_update().select_related(
        "nomina__periodo", "nomina__empresa", "empleado"
    ).get(pk=detail.pk, nomina__empresa=context.empresa)
    if detail.nomina.estado not in {"APROBADA", "CERRADA", "PAGADA"}:
        raise ValidationError("Solo se archiva el volante de una nómina aprobada.")
    existing = ReciboNomina.objects.filter(detalle=detail).first()
    if existing and existing.archivo:
        return existing
    if not all((detail.snapshot or {}).get(key) for key in ("employee", "period")):
        raise ValidationError("No hay evidencia histórica suficiente para archivar el volante.")
    content = payslip_pdf(detail)
    digest = hashlib.sha256(content).hexdigest()
    receipt = existing or ReciboNomina(detalle=detail, numero=f"VOL-{detail.nomina.numero}-{detail.empleado.codigo}")
    receipt.archivo.save(f"volante-{detail.pk}.pdf", ContentFile(content), save=False)
    receipt.snapshot = detail.snapshot
    receipt.contenido_hash = digest
    receipt.generado_por = context.usuario
    receipt.save()
    return receipt


def check_internal_consistency(obligation):
    """Control interno de vínculos y montos, independiente del extracto bancario."""
    issues = []
    effective = ZERO
    payments = list(obligation.pagos.filter(estado="EFECTIVO").select_related(
        "aplicacion_movimiento", "movimiento_tesoreria",
    ))
    entries = AsientoContable.objects.filter(
        empresa=obligation.empresa, estado="CONTABILIZADO", moneda=obligation.moneda,
        pk__in=[obligation.asiento_reconocimiento_id, *(p.asiento_pago_id for p in payments)],
    ).in_bulk()
    for payment in payments:
        effective += payment.monto
        movement = payment.movimiento_tesoreria
        link = getattr(payment, "aplicacion_movimiento", None)
        if (not movement or not link or link.movimiento_id != movement.pk or link.monto != payment.monto
                or payment.empresa_id != obligation.empresa_id or movement.empresa_id != obligation.empresa_id
                or movement.tipo != "EGRESO" or payment.moneda_id != obligation.moneda_id
                or movement.fecha != payment.fecha):
            issues.append("Aplicación de Tesorería inconsistente.")
            continue
        entry = entries.get(payment.asiento_pago_id)
        linked = link.origen == "EXISTENTE"
        expected = movement.monto if linked else payment.monto
        source = "MOVIMIENTO_TESORERIA" if linked else ("PAGO_REGALIA" if obligation.regalia_id else "PAGO_NOMINA")
        if (not entry or entry.origen_tipo != source or entry.origen_id != str(movement.pk if linked else payment.pk)
                or entry.total_debito != expected or entry.total_credito != expected
                or expected < payment.monto or (not linked and movement.monto != expected)):
            issues.append("Asiento de pago ausente o inconsistente.")
    if effective != obligation.importe_pagado or obligation.estado == "BLOQUEADA":
        issues.append("Pagos efectivos y saldo registrado requieren revisión.")
    if obligation.detalle_nomina_id:
        detail = obligation.detalle_nomina
        if (detail.neto != obligation.importe_reconocido or detail.neto != money(obligation.snapshot.get("neto"))
                or detail.ingresos - detail.deducciones != detail.neto or detail.nomina.empresa_id != obligation.empresa_id
                or detail.empleado_id != obligation.empleado_id):
            issues.append("El resultado de nómina no concilia con la obligación.")
        if detail.aplicaciones_obligaciones.exclude(estado="APLICADA").exists():
            issues.append("Hay descuentos no definitivos en la nómina.")
    elif (obligation.regalia.total_pagado != effective or obligation.regalia.empresa_id != obligation.empresa_id
          or obligation.regalia.empleado_id != obligation.empleado_id):
        issues.append("La regalía y sus aplicaciones no coinciden.")
    entry = entries.get(obligation.asiento_reconocimiento_id)
    covered = bool(obligation.regalia_id and obligation.reconocida_en and not obligation.asiento_reconocimiento_id
                   and obligation.provision_reconocida == money(obligation.snapshot.get("total_reconocido")))
    if not covered and (not entry or entry.origen_id != str(obligation.pk)
                        or entry.origen_tipo != f"{obligation.origen_tipo}_RECONOCIMIENTO"
                        or entry.total_debito != abs(obligation.diferencia_reconocida)
                        or entry.total_credito != entry.total_debito):
        issues.append("Reconocimiento contable pendiente o inconsistente.")
    cuts = []
    if obligation.regalia_id and obligation.reconocida_en:
        try:
            cuts = cortes_regalia(obligation, [])
            if any(row["saldo"] < ZERO for row in cuts):
                issues.append("Aplicación sin cobertura histórica. Revise el corte, el soporte y los ajustes.")
        except ValidationError as error:
            issues.extend(error.messages)
    return {
        "cortes": cuts,
        "importe_reconocido": money(obligation.importe_reconocido),
        "importe_pagado_guardado": money(obligation.importe_pagado),
        "importe_pagado_aplicaciones": effective,
        "retencion_documentada": obligation.retencion_documentada,
        "saldo": money(obligation.importe_reconocido - obligation.retencion_documentada - effective),
        "pagos_con_movimiento": sum(bool(p.movimiento_tesoreria_id) for p in payments),
        "pagos_efectivos": len(payments),
        "incidencias": list(dict.fromkeys(issues)),
        "cuadra": not issues,
        "reconocimiento_contable": bool(entry or covered),
    }
