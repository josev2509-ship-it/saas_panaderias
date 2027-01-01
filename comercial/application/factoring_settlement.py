from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.db.models import Max, Sum
from django.utils import timezone

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from conduces.services import obtener_empresa_usuario
from conduces.tenant_context import empresa_operativa_usuario
from core.domain.exceptions import CrossCompanyViolation
from comercial.models import (
    AplicacionCobro,
    CesionFactoring,
    CierreFactoring,
    ConfirmacionLiquidacionFactoring,
    HistorialCobro,
    HistorialFactoring,
    MovimientoCxC,
    MovimientoFactoring,
)


ZERO = Decimal("0.00")
CENT = Decimal("0.01")


@dataclass(frozen=True)
class CuadreFactoring:
    monto_cedido: Decimal
    pago_deudor_aplicado: Decimal
    saldo_deudor_cedido: Decimal
    comision_aplicada: Decimal
    comision_final: Decimal | None
    ajuste_comision: Decimal | None
    otras_deducciones_finales: Decimal | None
    neto_definitivo: Decimal | None
    depositos_efectivos: Decimal
    diferencia_firmada: Decimal | None
    pendiente_factor: Decimal | None
    exceso_factor: Decimal | None
    reserva_retenida: Decimal
    reserva_liberada: Decimal
    reserva_recibida: Decimal
    reserva_pendiente_liberar: Decimal
    reserva_liberada_pendiente_recibir: Decimal
    anticipo_recibido: Decimal
    anticipo_acordado: Decimal
    anticipo_pendiente: Decimal
    depositos_posteriores: Decimal
    porcentaje_equivalente: Decimal
    remanente_recibido: Decimal
    monto_no_aplicado: Decimal
    ultimo_deposito_en: object
    confirmacion: object
    cierre_vigente: object
    bloqueos: tuple[str, ...]
    listo_para_cerrar: bool
    cierre_historico_en_revision: bool

    @property
    def depositos_registrados(self):
        return self.depositos_efectivos


def _money(value):
    return Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def _hash(payload):
    contenido = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def _permission(context, codename):
    if not context.usuario or not context.usuario.has_perm(f"comercial.{codename}"):
        raise PermissionDenied
    if context.request is not None:
        if context.request.user.pk != context.usuario.pk:
            raise PermissionDenied
        empresa = obtener_empresa_usuario(context.request)
    else:
        empresa = empresa_operativa_usuario(context.usuario)
    if not empresa or empresa.pk != context.empresa.pk:
        raise CrossCompanyViolation("Empresa no autorizada para gestionar la cesión.")


def _audit(context, obj, description, before=None, after=None):
    registrar_evento(
        empresa=context.empresa,
        usuario=context.usuario,
        request=context.request,
        objeto=obj,
        modulo="o2c",
        accion=EventoAuditoria.Accion.OTRO,
        descripcion=description,
        datos_anteriores=before,
        datos_nuevos=after,
    )


def _active_movements(cesion):
    return cesion.movimientos.exclude(tipo="REVERSO").filter(reversion__isnull=True)


def _locked_cesion(*, context, cesion_id):
    cuenta_id = CesionFactoring.objects.values_list("cuenta_id", flat=True).get(
        pk=cesion_id, empresa=context.empresa
    )
    from comercial.models import CuentaPorCobrar

    cuenta = CuentaPorCobrar.objects.select_for_update().get(
        pk=cuenta_id, empresa=context.empresa
    )
    cesion = (
        CesionFactoring.objects.select_for_update(of=("self",))
        .select_related("cuenta__factura", "cuenta__factura_historica", "moneda")
        .get(pk=cesion_id, empresa=context.empresa, cuenta=cuenta)
    )
    if (cuenta.documento.empresa_id != cuenta.empresa_id
            or cuenta.cliente_id and cuenta.cliente.empresa_id != cuenta.empresa_id
            or cesion.moneda_id and cesion.moneda.empresa_id != cuenta.empresa_id):
        raise CrossCompanyViolation("La cesión no coincide con la empresa de origen.")
    return cuenta, cesion


def _movement_payload(
    *,
    cesion,
    tipo,
    monto,
    referencia,
    fecha_efectiva,
    observaciones,
    medio,
    monto_anticipo,
    monto_remanente,
    monto_reserva,
    monto_no_aplicado,
):
    return {
        "cesion": cesion.pk,
        "tipo": tipo,
        "monto": str(monto),
        "referencia": referencia,
        "fecha_efectiva": str(fecha_efectiva),
        "observaciones": observaciones,
        "medio": medio,
        "monto_anticipo": str(monto_anticipo),
        "monto_remanente": str(monto_remanente),
        "monto_reserva": str(monto_reserva),
        "monto_no_aplicado": str(monto_no_aplicado),
    }


def _same_existing_movement(existing, digest):
    if existing.hash_solicitud and existing.hash_solicitud != digest:
        raise ValidationError("La clave idempotente ya fue usada con otro movimiento.")
    if existing.reverso_de_id:
        raise ValidationError("Una solicitud revertida no puede reactivarse.")
    return existing


def _deposit_breakdown(
    *,
    cesion,
    monto,
    monto_anticipo,
    monto_remanente,
    monto_reserva,
    monto_no_aplicado,
):
    explicit = any(
        value is not None
        for value in (monto_anticipo, monto_remanente, monto_reserva, monto_no_aplicado)
    )
    if not explicit:
        anticipo_previo = min(_money(cesion.neto_recibido), _money(cesion.monto_anticipo_acordado))
        anticipo = min(monto, max(ZERO, _money(cesion.monto_anticipo_acordado) - anticipo_previo))
        return anticipo, monto - anticipo, ZERO, ZERO
    anticipo = _money(monto_anticipo)
    remanente = _money(monto_remanente)
    reserva = _money(monto_reserva)
    no_aplicado = _money(monto_no_aplicado)
    subtotal = anticipo + remanente + reserva + no_aplicado
    if subtotal > monto:
        raise ValidationError("El desglose del depósito excede el importe recibido.")
    if monto_no_aplicado is None:
        no_aplicado += monto - subtotal
    elif subtotal != monto:
        raise ValidationError("El desglose del depósito debe conservar el importe total.")
    return anticipo, remanente, reserva, no_aplicado


@transaction.atomic
def registrar_movimiento_factoring(
    *,
    context,
    cesion_id,
    tipo,
    monto,
    referencia="",
    fecha_efectiva=None,
    observaciones="",
    medio="TRANSFERENCIA",
    monto_anticipo=None,
    monto_remanente=None,
    monto_reserva=None,
    monto_no_aplicado=None,
    tasa_cambio=None,
):
    _permission(context, "gestionar_factoring_o2c")
    cuenta, cesion = _locked_cesion(context=context, cesion_id=cesion_id)
    if cesion.estado in {"LIQUIDADA", "CANCELADA", "RECHAZADA"}:
        raise ValidationError("La cesión no admite nuevos movimientos en su estado actual.")
    permitidos = {"DEPOSITO", "PAGO_ESTADO", "LIBERACION_RESERVA", "DESCUENTO_EXTERNO"}
    monto = _money(monto)
    if tipo not in permitidos or monto <= 0:
        raise ValidationError("Movimiento de factoring inválido.")
    clave = context.clave_idempotente or ""
    if not clave:
        raise ValidationError("La clave idempotente es obligatoria.")

    existing = MovimientoFactoring.objects.filter(
        cesion=cesion, clave_idempotencia=clave
    ).first()
    fecha_efectiva = fecha_efectiva or (existing.fecha_efectiva if existing else timezone.localdate())
    # En reintentos sin desglose no se recalcula el anticipo contra un neto ya actualizado.
    if tipo == "DEPOSITO" and existing and all(
        value is None for value in (monto_anticipo, monto_remanente, monto_reserva, monto_no_aplicado)
    ):
        anticipo, remanente = existing.monto_anticipo, existing.monto_remanente
        reserva, no_aplicado = existing.monto_reserva, existing.monto_no_aplicado
    elif tipo == "DEPOSITO":
        anticipo, remanente, reserva, no_aplicado = _deposit_breakdown(
            cesion=cesion,
            monto=monto,
            monto_anticipo=monto_anticipo,
            monto_remanente=monto_remanente,
            monto_reserva=monto_reserva,
            monto_no_aplicado=monto_no_aplicado,
        )
    else:
        anticipo = remanente = reserva = no_aplicado = ZERO

    payload = _movement_payload(
        cesion=cesion,
        tipo=tipo,
        monto=monto,
        referencia=(referencia or "").strip(),
        fecha_efectiva=fecha_efectiva,
        observaciones=(observaciones or "").strip(),
        medio=(medio or "").strip(),
        monto_anticipo=anticipo,
        monto_remanente=remanente,
        monto_reserva=reserva,
        monto_no_aplicado=no_aplicado,
    )
    if tipo == "PAGO_ESTADO":
        # La tasa es la del cobro, no necesariamente la de emisión.
        # En moneda base mantener intacta la huella histórica de reintento.
        if tasa_cambio is None:
            if not cuenta.moneda.es_base:
                raise ValidationError("Indique la tasa documentada del cobro en moneda extranjera.")
        else:
            try:
                tasa_cambio = Decimal(str(tasa_cambio))
            except (ValueError, ArithmeticError) as exc:
                raise ValidationError("Tasa de cobro inválida.") from exc
            if not tasa_cambio.is_finite() or tasa_cambio <= 0:
                raise ValidationError("La tasa del cobro debe ser positiva.")
            DecimalValidator(18, 6)(tasa_cambio)
            if cuenta.moneda.es_base and tasa_cambio != 1:
                raise ValidationError("La tasa de la moneda base debe ser uno.")
            if not cuenta.moneda.es_base:
                payload["tasa_cambio"] = format(tasa_cambio, ".6f")
    elif tasa_cambio is not None:
        raise ValidationError("La tasa de cobro solo corresponde al pago del deudor.")
    digest = _hash(payload)
    if existing:
        return _same_existing_movement(existing, digest)
    if tipo == "DEPOSITO" and referencia:
        duplicate = _active_movements(cesion).filter(
            tipo="DEPOSITO",
            referencia=referencia,
            monto=monto,
            fecha_efectiva=fecha_efectiva,
        ).first()
        if duplicate:
            raise ValidationError("El depósito bancario ya fue registrado.")

    recibo = None
    aplicado_cxc = ZERO
    if tipo == "PAGO_ESTADO":
        _permission(context, "registrar_cobro")
        aplicado_previo = _money(cesion.monto_pagado_estado)
        restante_cedido = _money(cesion.monto_cedido) - aplicado_previo
        if monto > restante_cedido or monto > _money(cuenta.saldo):
            raise ValidationError("El pago estatal excede la obligación cedida pendiente.")
        from comercial.application.o2c_full import aplicar_cobro, registrar_cobro

        child_key = f"{clave}:estado"[:64]
        child_context = replace(context, clave_idempotente=child_key)
        recibo = registrar_cobro(
            context=child_context,
            cliente=cuenta.cliente,
            moneda=cuenta.moneda,
            tasa_cambio=tasa_cambio,
            monto=monto,
            metodo="FACTORING",
            referencia=referencia or cesion.numero,
            fecha=fecha_efectiva,
        )
        aplicar_cobro(
            context=child_context,
            recibo_id=recibo.pk,
            cuenta_id=cuenta.pk,
            monto=monto,
        )
        aplicado_cxc = monto
    elif tipo == "LIBERACION_RESERVA":
        if monto > _money(cesion.retencion) - _money(cesion.monto_liberado):
            raise ValidationError("La liberación excede la reserva pendiente.")

    movimiento = MovimientoFactoring.objects.create(
        cesion=cesion,
        tipo=tipo,
        monto=monto,
        fecha_efectiva=fecha_efectiva,
        referencia=(referencia or "").strip(),
        observaciones=(observaciones or "").strip(),
        clave_idempotencia=clave,
        hash_solicitud=digest,
        creado_por=context.usuario,
        moneda=cesion.moneda,
        medio=(medio or "").strip(),
        monto_anticipo=anticipo,
        monto_remanente=remanente,
        monto_reserva=reserva,
        monto_no_aplicado=no_aplicado,
        aplicado_cxc=aplicado_cxc,
        recibo_cobro=recibo,
    )
    if tipo == "DEPOSITO":
        cesion.neto_recibido = _money(cesion.neto_recibido) + monto
    elif tipo == "PAGO_ESTADO":
        cesion.monto_pagado_estado = _money(cesion.monto_pagado_estado) + aplicado_cxc
        if cesion.monto_pagado_estado >= cesion.monto_cedido:
            cesion.estado = "PAGADA_ESTADO"
    elif tipo == "LIBERACION_RESERVA":
        cesion.monto_liberado = _money(cesion.monto_liberado) + monto
    else:
        cesion.descuentos_adicionales = _money(cesion.descuentos_adicionales) + monto
    cesion.saldo_pendiente = max(ZERO, _money(cesion.monto_cedido) - _money(cesion.monto_pagado_estado))
    cesion.version_operativa += 1
    cesion.save()
    _audit(
        context,
        cesion,
        f"Movimiento de factoring {tipo.lower()} registrado.",
        after={"movimiento_id": movimiento.pk, "monto": str(monto)},
    )
    return movimiento


def calcular_cuadre_factoring(cesion):
    cuenta = cesion.cuenta
    activos = _active_movements(cesion)
    depositos = _money(cesion.neto_recibido)
    desglose = activos.filter(tipo="DEPOSITO").aggregate(
        anticipo=Sum("monto_anticipo"),
        remanente=Sum("monto_remanente"),
        reserva=Sum("monto_reserva"),
        no_aplicado=Sum("monto_no_aplicado"),
        ultimo=Max("fecha_efectiva"),
    )
    pago_deudor_movimientos = _money(
        activos.filter(tipo="PAGO_ESTADO").aggregate(total=Sum("aplicado_cxc"))["total"]
    )
    pago_deudor = max(pago_deudor_movimientos, _money(cesion.monto_pagado_estado))
    saldo_deudor = _money(cesion.monto_cedido) - pago_deudor
    confirmacion = cesion.confirmaciones_liquidacion.filter(vigente=True).first()
    cierre_vigente = cesion.cierres.filter(estado="VIGENTE").first()
    cierre_historico = cesion.estado == "LIQUIDADA" and cierre_vigente is None
    comision_final = otras = neto = diferencia = pendiente = exceso = ajuste = None
    if confirmacion:
        comision_final = _money(confirmacion.comision_final)
        otras = _money(confirmacion.otras_deducciones_finales)
        ajuste = _money(confirmacion.ajuste_comision_aplicada)
        neto = _money(cesion.monto_cedido) - comision_final - otras
        diferencia = neto - depositos
        pendiente = max(ZERO, diferencia)
        exceso = max(ZERO, -diferencia)

    retenida = _money(cesion.retencion)
    liberada = _money(cesion.monto_liberado)
    recibida = _money(desglose["reserva"])
    pendiente_liberar = max(ZERO, retenida - liberada)
    liberada_pendiente = max(ZERO, min(retenida, liberada) - recibida)
    no_aplicado = _money(desglose["no_aplicado"])
    anticipo_acordado = _money(cesion.monto_anticipo_acordado)
    anticipo_recibido = _money(desglose["anticipo"])
    if not activos.filter(tipo="DEPOSITO").exists():
        anticipo_recibido = min(depositos, anticipo_acordado)
    anticipo_pendiente = max(ZERO, anticipo_acordado - anticipo_recibido)
    depositos_posteriores = max(ZERO, depositos - anticipo_recibido)
    base_anticipo = _money(cesion.base_anticipo)
    porcentaje_equivalente = (
        (anticipo_acordado / base_anticipo * Decimal("100")).quantize(CENT)
        if base_anticipo
        else ZERO
    )
    bloqueos = []
    if cuenta.empresa_id != cesion.empresa_id:
        bloqueos.append("La cesión y la cuenta por cobrar pertenecen a empresas distintas.")
    origenes = int(bool(cuenta.factura_id)) + int(bool(cuenta.factura_historica_id))
    if origenes != 1:
        bloqueos.append("La cuenta por cobrar no tiene un origen documental inequívoco.")
    if not cesion.moneda_id or not cuenta.moneda_id:
        bloqueos.append("La moneda de la cesión y de la cuenta debe estar identificada.")
    elif cesion.moneda_id != cuenta.moneda_id:
        bloqueos.append("La moneda de la cesión no coincide con la cuenta por cobrar.")
    if activos.filter(fecha_efectiva__isnull=True).exists():
        bloqueos.append("Hay movimientos sin fecha efectiva acreditada. Revise el soporte antes del cierre.")
    if cierre_historico:
        bloqueos.append("Cierre histórico sin cuadre durable; requiere revisión y reapertura expresa.")
    if cesion.estado in {"CANCELADA", "RECHAZADA"}:
        bloqueos.append("El estado de la cesión no admite cierre.")
    if not confirmacion:
        bloqueos.append("Falta confirmar la comisión y deducciones definitivas.")
    if saldo_deudor != 0:
        bloqueos.append(f"La obligación cedida del deudor mantiene {saldo_deudor:.2f} pendiente.")
    if diferencia is not None and diferencia > 0:
        bloqueos.append(f"Faltan depósitos efectivos por {diferencia:.2f}.")
    if diferencia is not None and diferencia < 0:
        bloqueos.append(f"Existe un exceso o desajuste de depósitos por {-diferencia:.2f}.")
    if no_aplicado:
        bloqueos.append(f"Existen {no_aplicado:.2f} recibidos sin atribución definitiva.")
    if pendiente_liberar:
        bloqueos.append(f"Falta liberar reserva por {pendiente_liberar:.2f}.")
    if liberada_pendiente:
        bloqueos.append(f"Hay reserva liberada pendiente de recibir por {liberada_pendiente:.2f}.")
    if retenida and recibida < retenida:
        faltante = retenida - recibida
        texto = f"Falta identificar el depósito de reserva por {faltante:.2f}."
        if texto not in bloqueos:
            bloqueos.append(texto)
    if activos.filter(tipo="DEPOSITO", referencia="").exists() and not cesion.referencia_desembolso:
        bloqueos.append("Hay depósitos sin referencia bancaria o documental.")
    if activos.filter(tipo="PAGO_ESTADO", referencia="").exists():
        bloqueos.append("El pago estatal requiere referencia documental.")
    if confirmacion and neto is not None and neto < 0:
        bloqueos.append("Las deducciones definitivas exceden el monto cedido.")
    return CuadreFactoring(
        monto_cedido=_money(cesion.monto_cedido),
        pago_deudor_aplicado=pago_deudor,
        saldo_deudor_cedido=saldo_deudor,
        comision_aplicada=_money(cesion.comision),
        comision_final=comision_final,
        ajuste_comision=ajuste,
        otras_deducciones_finales=otras,
        neto_definitivo=neto,
        depositos_efectivos=depositos,
        diferencia_firmada=diferencia,
        pendiente_factor=pendiente,
        exceso_factor=exceso,
        reserva_retenida=retenida,
        reserva_liberada=liberada,
        reserva_recibida=recibida,
        reserva_pendiente_liberar=pendiente_liberar,
        reserva_liberada_pendiente_recibir=liberada_pendiente,
        anticipo_recibido=anticipo_recibido,
        anticipo_acordado=anticipo_acordado,
        anticipo_pendiente=anticipo_pendiente,
        depositos_posteriores=depositos_posteriores,
        porcentaje_equivalente=porcentaje_equivalente,
        remanente_recibido=_money(desglose["remanente"]),
        monto_no_aplicado=no_aplicado,
        ultimo_deposito_en=desglose["ultimo"],
        confirmacion=confirmacion,
        cierre_vigente=cierre_vigente,
        bloqueos=tuple(bloqueos),
        listo_para_cerrar=not bloqueos and cesion.estado != "LIQUIDADA",
        cierre_historico_en_revision=cierre_historico,
    )


@transaction.atomic
def confirmar_condiciones_liquidacion(
    *,
    context,
    cesion_id,
    modalidad_comision,
    base_comision,
    tasa_comision=0,
    comision_final=None,
    otras_deducciones_finales=0,
    referencia,
    fecha_efectiva=None,
):
    _permission(context, "gestionar_factoring_o2c")
    _, cesion = _locked_cesion(context=context, cesion_id=cesion_id)
    if cesion.estado in {"LIQUIDADA", "CANCELADA", "RECHAZADA"}:
        raise ValidationError("La cesión no admite confirmar una liquidación en su estado actual.")
    clave = context.clave_idempotente or ""
    if not clave:
        raise ValidationError("La clave idempotente es obligatoria.")
    base = _money(base_comision)
    tasa = Decimal(str(tasa_comision or 0)).quantize(Decimal("0.0001"))
    if base <= 0 or modalidad_comision not in {"MONTO_FIJO", "PORCENTAJE"}:
        raise ValidationError("La modalidad y base de comisión son obligatorias.")
    if modalidad_comision == "PORCENTAJE":
        if tasa < 0 or tasa > 100:
            raise ValidationError("La tasa de comisión es inválida.")
        final = (base * tasa / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)
    else:
        final = _money(comision_final)
    otras = _money(otras_deducciones_finales)
    referencia = (referencia or "").strip()
    if final < 0 or otras < 0 or not referencia:
        raise ValidationError("Los importes definitivos y su referencia deben estar completos.")
    if final + otras > _money(cesion.monto_cedido):
        raise ValidationError("Las deducciones definitivas exceden el monto cedido.")
    payload = {
        "cesion": cesion.pk,
        "modalidad": modalidad_comision,
        "base": str(base),
        "tasa": str(tasa),
        "final": str(final),
        "otras": str(otras),
        "referencia": referencia,
        "fecha": str(fecha_efectiva or timezone.localdate()),
    }
    digest = _hash(payload)
    existing = ConfirmacionLiquidacionFactoring.objects.filter(
        cesion=cesion, clave_idempotencia=clave
    ).first()
    if existing:
        if existing.hash_solicitud != digest:
            raise ValidationError("La clave idempotente ya fue usada con otra confirmación.")
        return existing
    anterior = cesion.confirmaciones_liquidacion.select_for_update().filter(vigente=True).first()
    if anterior:
        anterior.vigente = False
        anterior.save(update_fields=["vigente"])
    version = (cesion.confirmaciones_liquidacion.aggregate(maximo=Max("version"))["maximo"] or 0) + 1
    aplicadas = _money(cesion.costo_financiero) + _money(cesion.descuentos_adicionales)
    confirmacion = ConfirmacionLiquidacionFactoring.objects.create(
        cesion=cesion,
        version=version,
        modalidad_comision=modalidad_comision,
        base_comision=base,
        tasa_comision=tasa,
        comision_final=final,
        otras_deducciones_finales=otras,
        ajuste_comision_aplicada=final - _money(cesion.comision),
        ajuste_otras_deducciones=otras - aplicadas,
        referencia=referencia,
        fecha_efectiva=fecha_efectiva or timezone.localdate(),
        clave_idempotencia=clave,
        hash_solicitud=digest,
        confirmado_por=context.usuario,
    )
    cesion.version_operativa += 1
    cesion.save(update_fields=["version_operativa", "actualizado_en"])
    _audit(
        context,
        cesion,
        "Condiciones definitivas de liquidación de factoring confirmadas.",
        before={"confirmacion_id": getattr(anterior, "pk", None)},
        after={
            "confirmacion_id": confirmacion.pk,
            "comision_final": str(final),
            "ajuste_comision": str(confirmacion.ajuste_comision_aplicada),
        },
    )
    return confirmacion


@transaction.atomic
def cerrar_factoring(*, context, cesion_id, version_esperada):
    _permission(context, "cerrar_factoring_o2c")
    _, cesion = _locked_cesion(context=context, cesion_id=cesion_id)
    clave = context.clave_idempotente or ""
    if not clave:
        raise ValidationError("La clave idempotente es obligatoria.")
    existing = CierreFactoring.objects.filter(cesion=cesion, clave_idempotencia=clave).first()
    payload = {"cesion": cesion.pk, "version": int(version_esperada)}
    digest = _hash(payload)
    if existing:
        if existing.hash_solicitud != digest:
            raise ValidationError("La clave idempotente ya fue usada con otro cierre.")
        return existing
    if cesion.estado == "LIQUIDADA":
        raise ValidationError("La cesión ya está liquidada.")
    if int(version_esperada) != cesion.version_operativa:
        raise ValidationError("El cuadre cambió; actualice la ficha antes de confirmar.")
    cuadre = calcular_cuadre_factoring(cesion)
    if cuadre.bloqueos:
        raise ValidationError("No se puede cerrar: " + " ".join(cuadre.bloqueos))
    ciclo = (cesion.cierres.aggregate(maximo=Max("ciclo"))["maximo"] or 0) + 1
    anterior = cesion.cierres.filter(estado="REABIERTO").order_by("-ciclo").first()
    now = timezone.now()
    cierre = CierreFactoring.objects.create(
        cesion=cesion,
        ciclo=ciclo,
        estado_anterior=cesion.estado,
        version_operativa=cesion.version_operativa,
        confirmacion=cuadre.confirmacion,
        cierre_anterior=anterior,
        monto_cedido=cuadre.monto_cedido,
        comision_final=cuadre.comision_final,
        otras_deducciones=cuadre.otras_deducciones_finales,
        neto_definitivo=cuadre.neto_definitivo,
        depositos_efectivos=cuadre.depositos_efectivos,
        diferencia_firmada=cuadre.diferencia_firmada,
        reserva_retenida=cuadre.reserva_retenida,
        reserva_liberada=cuadre.reserva_liberada,
        reserva_recibida=cuadre.reserva_recibida,
        pago_deudor_aplicado=cuadre.pago_deudor_aplicado,
        ultimo_deposito_en=cuadre.ultimo_deposito_en,
        clave_idempotencia=clave,
        hash_solicitud=digest,
        cerrado_por=context.usuario,
        cerrado_en=now,
    )
    estado_anterior = cesion.estado
    cesion.estado = "LIQUIDADA"
    cesion.liquidado_en = now
    cesion.version_operativa += 1
    cesion.save(update_fields=["estado", "liquidado_en", "version_operativa", "actualizado_en"])
    HistorialFactoring.objects.create(
        cesion=cesion,
        estado_anterior=estado_anterior,
        estado_nuevo="LIQUIDADA",
        usuario=context.usuario,
    )
    _audit(context, cesion, "Cierre de factoring confirmado.", after={"cierre_id": cierre.pk})
    return cierre


def _historical_previous_state(cesion):
    if _money(cesion.monto_pagado_estado) >= _money(cesion.monto_cedido):
        return "PAGADA_ESTADO"
    if _money(cesion.neto_recibido) > 0:
        return "DESEMBOLSADA"
    return "CEDIDA"


@transaction.atomic
def reabrir_factoring(*, context, cesion_id, motivo, cierre_id=None):
    _permission(context, "reabrir_factoring_o2c")
    _, cesion = _locked_cesion(context=context, cesion_id=cesion_id)
    clave = context.clave_idempotente or ""
    motivo = (motivo or "").strip()
    if not clave or not motivo:
        raise ValidationError("La clave idempotente y el motivo son obligatorios.")
    if cierre_id:
        cierre = CierreFactoring.objects.select_for_update().get(
            pk=cierre_id, cesion=cesion
        )
        payload = {"cesion": cesion.pk, "cierre": cierre.pk, "motivo": motivo}
        digest = _hash(payload)
        if cierre.clave_reapertura:
            if cierre.clave_reapertura == clave and cierre.hash_reapertura == digest:
                return cierre
            raise ValidationError("El cierre indicado ya fue reabierto.")
        vigente = cesion.cierres.filter(estado="VIGENTE").first()
        if vigente is None or vigente.pk != cierre.pk or cesion.estado != "LIQUIDADA":
            raise ValidationError("La reapertura no corresponde al cierre vigente.")
    else:
        if cesion.estado != "LIQUIDADA" or cesion.cierres.filter(estado="VIGENTE").exists():
            raise ValidationError("Solo un cierre histórico sin respaldo admite esta revisión.")
        existing = cesion.cierres.filter(clave_reapertura=clave).first()
        payload = {"cesion": cesion.pk, "cierre": "HISTORICO", "motivo": motivo}
        digest = _hash(payload)
        if existing:
            if existing.hash_reapertura != digest:
                raise ValidationError("La clave idempotente ya fue usada con otra reapertura.")
            return existing
        ciclo = (cesion.cierres.aggregate(maximo=Max("ciclo"))["maximo"] or 0) + 1
        cuadre = calcular_cuadre_factoring(cesion)
        cierre = CierreFactoring.objects.create(
            cesion=cesion,
            ciclo=ciclo,
            estado="REABIERTO",
            estado_anterior=_historical_previous_state(cesion),
            version_operativa=cesion.version_operativa,
            confirmacion=cuadre.confirmacion,
            historico_sin_respaldo=True,
            monto_cedido=cuadre.monto_cedido,
            comision_final=cuadre.comision_final or ZERO,
            otras_deducciones=cuadre.otras_deducciones_finales or ZERO,
            neto_definitivo=cuadre.neto_definitivo or ZERO,
            depositos_efectivos=cuadre.depositos_efectivos,
            diferencia_firmada=cuadre.diferencia_firmada or ZERO,
            reserva_retenida=cuadre.reserva_retenida,
            reserva_liberada=cuadre.reserva_liberada,
            reserva_recibida=cuadre.reserva_recibida,
            pago_deudor_aplicado=cuadre.pago_deudor_aplicado,
            ultimo_deposito_en=cuadre.ultimo_deposito_en,
            clave_idempotencia=f"historico:{clave}"[:64],
            hash_solicitud=_hash({"historico": cesion.pk, "ciclo": ciclo}),
            cerrado_en=cesion.liquidado_en,
        )
    cierre.estado = "REABIERTO"
    cierre.clave_reapertura = clave
    cierre.hash_reapertura = digest
    cierre.motivo_reapertura = motivo
    cierre.reabierto_por = context.usuario
    cierre.reabierto_en = timezone.now()
    cierre.save(
        update_fields=[
            "estado",
            "clave_reapertura",
            "hash_reapertura",
            "motivo_reapertura",
            "reabierto_por",
            "reabierto_en",
        ]
    )
    anterior = cesion.estado
    cesion.estado = cierre.estado_anterior
    cesion.liquidado_en = None
    cesion.version_operativa += 1
    cesion.save(update_fields=["estado", "liquidado_en", "version_operativa", "actualizado_en"])
    HistorialFactoring.objects.create(
        cesion=cesion,
        estado_anterior=anterior,
        estado_nuevo=cesion.estado,
        usuario=context.usuario,
    )
    _audit(
        context,
        cesion,
        "Cierre de factoring reabierto.",
        after={"cierre_id": cierre.pk, "motivo": motivo},
    )
    return cierre


def _reverse_state_payment(*, cuenta, movimiento, cesion, usuario):
    recibo = movimiento.recibo_cobro
    if not recibo:
        raise ValidationError("El pago estatal histórico no tiene una aplicación reversible vinculada.")
    recibo = type(recibo).objects.select_for_update().get(pk=recibo.pk)
    aplicaciones = list(
        AplicacionCobro.objects.select_for_update().filter(recibo=recibo, revertida=False)
    )
    for aplicacion in aplicaciones:
        anterior = cuenta.saldo
        cuenta.saldo += aplicacion.monto
        cuenta.estado = "CEDIDA_FACTORING" if cuenta.saldo > 0 else "COBRADA"
        cuenta.save(update_fields=["saldo", "estado", "actualizado_en"])
        if cuenta.factura_id:
            factura = cuenta.factura
            factura.estado = "CEDIDA_FACTORING" if cuenta.saldo > 0 else "COBRADA"
            factura.save(update_fields=["estado", "actualizado_en"])
        aplicacion.revertida = True
        aplicacion.save(update_fields=["revertida"])
        MovimientoCxC.objects.create(
            cuenta=cuenta,
            tipo="REVERSO",
            monto=aplicacion.monto,
            saldo_anterior=anterior,
            saldo_posterior=cuenta.saldo,
            referencia=recibo.numero,
        )
    anterior_recibo = recibo.estado
    recibo.estado = "REVERTIDO"
    recibo.save(update_fields=["estado", "actualizado_en"])
    HistorialCobro.objects.create(
        recibo=recibo,
        estado_anterior=anterior_recibo,
        estado_nuevo="REVERTIDO",
        usuario=usuario,
    )
    cesion.monto_pagado_estado = max(
        ZERO, _money(cesion.monto_pagado_estado) - _money(movimiento.aplicado_cxc)
    )


@transaction.atomic
def revertir_movimiento_factoring(*, context, cesion_id, movimiento_id, motivo):
    _permission(context, "revertir_movimiento_factoring")
    cuenta, cesion = _locked_cesion(context=context, cesion_id=cesion_id)
    if cesion.estado == "LIQUIDADA" or cesion.cierres.filter(estado="VIGENTE").exists():
        raise ValidationError("Reabra el cierre vigente antes de revertir movimientos que lo sustentan.")
    if cesion.estado in {"CANCELADA", "RECHAZADA"}:
        raise ValidationError("La cesión no admite reversiones en su estado actual.")
    original = MovimientoFactoring.objects.select_for_update().get(
        pk=movimiento_id, cesion=cesion
    )
    if original.tipo == "REVERSO":
        raise ValidationError("No se revierte un movimiento de reversión.")
    if original.clave_idempotencia.startswith("desembolso:"):
        raise ValidationError(
            "El desembolso integrado requiere una reversión financiera integral; "
            "no puede revertirse aisladamente desde factoring."
        )
    motivo = (motivo or "").strip()
    clave = context.clave_idempotente or ""
    if not motivo or not clave:
        raise ValidationError("La clave idempotente y el motivo son obligatorios.")
    payload = {"cesion": cesion.pk, "movimiento": original.pk, "motivo": motivo}
    digest = _hash(payload)
    existing = MovimientoFactoring.objects.filter(reverso_de=original).first()
    if existing:
        if existing.clave_idempotencia == clave and existing.hash_solicitud == digest:
            return existing
        raise ValidationError("El movimiento ya tiene una reversión vinculada.")
    if original.tipo == "DEPOSITO":
        cesion.neto_recibido = max(ZERO, _money(cesion.neto_recibido) - _money(original.monto))
    elif original.tipo == "PAGO_ESTADO":
        _reverse_state_payment(
            cuenta=cuenta, movimiento=original, cesion=cesion, usuario=context.usuario
        )
    elif original.tipo == "LIBERACION_RESERVA":
        cesion.monto_liberado = max(ZERO, _money(cesion.monto_liberado) - _money(original.monto))
    elif original.tipo == "DESCUENTO_EXTERNO":
        cesion.descuentos_adicionales = max(
            ZERO, _money(cesion.descuentos_adicionales) - _money(original.monto)
        )
    reverso = MovimientoFactoring.objects.create(
        cesion=cesion,
        tipo="REVERSO",
        monto=original.monto,
        fecha_efectiva=timezone.localdate(),
        referencia=f"REV-{original.referencia or original.pk}"[:100],
        observaciones=f"Reversión vinculada: {motivo}",
        clave_idempotencia=clave,
        hash_solicitud=digest,
        creado_por=context.usuario,
        moneda=original.moneda or cesion.moneda,
        medio=original.medio,
        reverso_de=original,
        motivo_reversion=motivo,
    )
    cesion.saldo_pendiente = max(
        ZERO, _money(cesion.monto_cedido) - _money(cesion.monto_pagado_estado)
    )
    cesion.version_operativa += 1
    cesion.save()
    _audit(
        context,
        cesion,
        "Movimiento de factoring revertido.",
        after={"original_id": original.pk, "reverso_id": reverso.pk, "motivo": motivo},
    )
    return reverso
