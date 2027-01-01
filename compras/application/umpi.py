import hashlib
import json
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from comercial.models import CesionFactoring, CuentaPorCobrar
from contabilidad.models import (
    AplicacionUMPI,
    CuentaPorPagarEnterprise,
    LineaAplicacionUMPI,
)
from compras.models import Proveedor
from conduces.tenant_context import empresa_operativa_usuario
from conduces.services import obtener_empresa_usuario
from core.domain.exceptions import CrossCompanyViolation

from .settlements import (
    _validar_destino,
    aplicar_compensacion_aprobada,
    aprobar_compensacion,
    proponer_compensacion,
    _revertir_compensacion,
)


FACTORING_TERMINAL = {"LIQUIDADA", "RECHAZADA", "CANCELADA"}
CUENTAS_CERRADAS = {"COBRADA", "CANCELADA"}
CXP_CERRADAS = {"PAGADA", "ANULADA"}


def _autorizar(context, accion="aplicar"):
    if not context.usuario or not context.usuario.has_perm(f"contabilidad.{accion}_compensacion_p2p"):
        raise PermissionDenied
    if context.request is not None:
        if context.request.user.pk != context.usuario.pk:
            raise PermissionDenied
        empresa = obtener_empresa_usuario(context.request)
    else:
        empresa = empresa_operativa_usuario(context.usuario)
    if (not empresa or empresa.pk != context.empresa.pk or not empresa.modulo_compras
            or not context.usuario.is_active):
        raise CrossCompanyViolation("El movimiento no está autorizado en esta empresa.")


def _decimal(value):
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError("El importe de la aplicación no es válido.") from exc
    if not amount.is_finite() or amount <= 0:
        raise ValidationError("Los importes de aplicación deben ser mayores que cero.")
    return amount


def _payload_hash(*, proveedor_id, cuenta_cobrar_id, cesion_factoring_id, moneda_id,
                  referencia, periodo_referencia, fecha_documento, soporte_referencia, lineas):
    payload = {
        "proveedor_id": int(proveedor_id),
        "cuenta_cobrar_id": int(cuenta_cobrar_id),
        "cesion_factoring_id": int(cesion_factoring_id) if cesion_factoring_id else None,
        "moneda_id": int(moneda_id),
        "referencia": str(referencia).strip(),
        "periodo_referencia": str(periodo_referencia or "").strip(),
        "fecha_documento": str(fecha_documento),
        "soporte_referencia": str(soporte_referencia or "").strip(),
        "lineas": sorted(
            ({"cuenta_pagar_id": int(item["cuenta_pagar_id"]), "monto": str(_decimal(item["monto"]))}
             for item in lineas),
            key=lambda item: item["cuenta_pagar_id"],
        ),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _factoring(cuenta):
    try:
        return cuenta.cesion_factoring
    except CesionFactoring.DoesNotExist:
        return None


def _validar_cuenta_cobrar(cuenta, moneda_id):
    if (cuenta.documento.empresa_id != cuenta.empresa_id
            or cuenta.moneda_id and cuenta.moneda.empresa_id != cuenta.empresa_id
            or cuenta.cliente_id and cuenta.cliente.empresa_id != cuenta.empresa_id):
        raise ValidationError("Origen de CxC incompatible con la empresa.")
    if cuenta.estado in CUENTAS_CERRADAS or cuenta.saldo <= 0:
        raise ValidationError("La cuenta por cobrar no admite aplicaciones de proveedores.")
    if not cuenta.moneda_id or cuenta.moneda_id != int(moneda_id) or not cuenta.moneda.activa:
        raise ValidationError("La moneda de la CxC no coincide con la aplicación de proveedores.")


def _validar_cxp(cuenta, *, proveedor_id, moneda_id, monto):
    if cuenta.proveedor_id != int(proveedor_id):
        raise ValidationError("Todas las facturas de proveedores deben pertenecer al proveedor seleccionado.")
    if (cuenta.factura.empresa_id != cuenta.empresa_id
            or cuenta.proveedor.empresa_id != cuenta.empresa_id
            or cuenta.factura.proveedor_id != cuenta.proveedor_id
            or cuenta.factura.moneda_id != cuenta.moneda_id
            or cuenta.moneda.empresa_id != cuenta.empresa_id):
        raise ValidationError("Documento de proveedor incompatible con la CxP.")
    if cuenta.moneda_id != int(moneda_id):
        raise ValidationError("Todas las facturas de proveedores deben usar la misma moneda de la CxC.")
    if cuenta.bloqueada:
        raise ValidationError("La CxP se encuentra bloqueada.")
    if cuenta.estado in CXP_CERRADAS or cuenta.factura.estado in CXP_CERRADAS or cuenta.saldo <= 0:
        raise ValidationError("Una factura de proveedor pagada o anulada no puede aplicarse.")
    if monto > cuenta.saldo:
        raise ValidationError("El importe propuesto excede el saldo actual de una factura de proveedor.")


def _auditar(context, objeto, descripcion, datos):
    registrar_evento(
        empresa=context.empresa,
        usuario=context.usuario,
        request=context.request,
        objeto=objeto,
        modulo="compras",
        accion=EventoAuditoria.Accion.OTRO,
        descripcion=descripcion,
        datos_nuevos=datos,
    )


@transaction.atomic
def proponer_aplicacion_umpi(
    *, context, proveedor_id, cuenta_cobrar_id, moneda_id, referencia,
    fecha_documento, lineas, clave_idempotencia, periodo_referencia="",
    soporte_referencia="", cesion_factoring_id=None,
):
    _autorizar(context)
    clave_idempotencia = (clave_idempotencia or "").strip()
    if not clave_idempotencia or len(clave_idempotencia) > AplicacionUMPI._meta.get_field("clave_idempotencia").max_length:
        raise ValidationError("La clave de idempotencia es obligatoria.")
    if not (referencia or "").strip() or not lineas:
        raise ValidationError("La referencia y al menos una factura de proveedor son obligatorias.")
    try:
        ids = [int(item["cuenta_pagar_id"]) for item in lineas]
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValidationError("Revise los identificadores de las facturas de proveedores.") from exc
    if len(ids) != len(set(ids)):
        raise ValidationError("Una factura de proveedor no puede repetirse dentro de la propuesta.")
    contenido_hash = _payload_hash(
        proveedor_id=proveedor_id,
        cuenta_cobrar_id=cuenta_cobrar_id,
        cesion_factoring_id=cesion_factoring_id,
        moneda_id=moneda_id,
        referencia=referencia,
        periodo_referencia=periodo_referencia,
        fecha_documento=fecha_documento,
        soporte_referencia=soporte_referencia,
        lineas=lineas,
    )
    # Mutex por empresa para resolver de manera determinista dos propuestas
    # concurrentes con la misma clave, incluso si apuntan a documentos distintos.
    context.empresa.__class__.objects.select_for_update().get(pk=context.empresa.pk)
    existente = AplicacionUMPI.objects.filter(
        empresa=context.empresa, clave_idempotencia=clave_idempotencia
    ).first()
    if existente:
        if existente.contenido_hash != contenido_hash:
            raise ValidationError("La clave de idempotencia ya fue usada con otro contenido.")
        return existente

    proveedor = Proveedor.objects.get(pk=proveedor_id, empresa=context.empresa)
    cuenta = CuentaPorCobrar.objects.select_related("cesion_factoring").get(
        pk=cuenta_cobrar_id, empresa=context.empresa
    )
    _validar_cuenta_cobrar(cuenta, moneda_id)
    cesion = _factoring(cuenta)
    if cesion and cesion.empresa_id != context.empresa.pk:
        raise ValidationError("Cesión no disponible en la empresa.")
    if cesion_factoring_id:
        if not cesion or cesion.pk != int(cesion_factoring_id):
            raise ValidationError("La cesión de factoring no corresponde a la CxC seleccionada.")
    elif cesion and cesion.estado not in FACTORING_TERMINAL:
        raise ValidationError("Debe declarar la cesión de factoring activa antes de guardar la propuesta.")

    cuentas = {
        item.pk: item
        for item in CuentaPorPagarEnterprise.objects.filter(
            pk__in=ids, empresa=context.empresa
        ).select_related("factura", "moneda")
    }
    if set(cuentas) != set(ids):
        raise ValidationError("Una o más facturas de proveedores no pertenecen a la empresa activa.")

    montos = {}
    for item in lineas:
        cuenta_pagar = cuentas[int(item["cuenta_pagar_id"])]
        amount = _decimal(item["monto"])
        _validar_cxp(
            cuenta_pagar, proveedor_id=proveedor.pk, moneda_id=moneda_id, monto=amount
        )
        montos[cuenta_pagar.pk] = amount
    total = sum(montos.values(), Decimal("0"))
    if total > cuenta.saldo:
        raise ValidationError("El total propuesto excede el saldo de la CxC.")

    aplicacion = AplicacionUMPI.objects.create(
        empresa=context.empresa,
        proveedor=proveedor,
        cuenta_cobrar=cuenta,
        cesion_factoring=cesion if cesion_factoring_id else None,
        moneda_id=moneda_id,
        referencia=referencia.strip(),
        periodo_referencia=(periodo_referencia or "").strip(),
        fecha_documento=fecha_documento,
        soporte_referencia=(soporte_referencia or "").strip(),
        total_propuesto=total,
        clave_idempotencia=clave_idempotencia,
        contenido_hash=contenido_hash,
        creado_por=context.usuario,
    )
    LineaAplicacionUMPI.objects.bulk_create(
        [
            LineaAplicacionUMPI(
                aplicacion=aplicacion,
                cuenta_pagar=cuentas[cuenta_id],
                factura_proveedor=cuentas[cuenta_id].factura,
                moneda_id=moneda_id,
                monto_original=cuentas[cuenta_id].monto_original,
                saldo_preliminar=cuentas[cuenta_id].saldo,
                monto_propuesto=monto,
            )
            for cuenta_id, monto in sorted(montos.items())
        ]
    )
    _auditar(
        context,
        aplicacion,
        "Propuesta de aplicación registrada sin efectos financieros.",
        {"estado": "PROPUESTA", "lineas": len(montos), "total": str(total)},
    )
    return aplicacion


@transaction.atomic
def aplicar_aplicacion_umpi(*, context, aplicacion_id):
    _autorizar(context)
    aplicacion = AplicacionUMPI.objects.select_for_update().get(
        pk=aplicacion_id, empresa=context.empresa
    )
    if aplicacion.estado in {"APLICADA", "PARCIALMENTE_REVERSADA", "REVERSADA"}:
        return aplicacion
    if aplicacion.estado != "PROPUESTA":
        raise ValidationError("Solo una propuesta de aplicación vigente puede aplicarse.")

    # Orden de bloqueo obligatorio: primero CxC y luego las CxP por PK estable.
    cuenta = CuentaPorCobrar.objects.select_for_update().get(
        pk=aplicacion.cuenta_cobrar_id, empresa=context.empresa
    )
    _validar_cuenta_cobrar(cuenta, aplicacion.moneda_id)
    cesion = _factoring(cuenta)
    if cesion and cesion.estado not in FACTORING_TERMINAL:
        raise ValidationError(
            "La CxC tiene factoring activo. El tratamiento de deducciones de terceros "
            "debe resolverse antes de aplicar facturas de proveedores."
        )

    lineas = list(
        aplicacion.lineas.select_for_update().select_related("cuenta_pagar__factura")
        .order_by("cuenta_pagar_id")
    )
    cuentas = list(
        CuentaPorPagarEnterprise.objects.select_for_update()
        .filter(pk__in=[linea.cuenta_pagar_id for linea in lineas], empresa=context.empresa)
        .select_related("factura")
        .order_by("pk")
    )
    por_id = {item.pk: item for item in cuentas}
    if not lineas or len(por_id) != len(lineas):
        raise ValidationError("No fue posible resolver todas las CxP de la propuesta de aplicación.")
    total = Decimal("0")
    for linea in lineas:
        cxp = por_id[linea.cuenta_pagar_id]
        if (linea.factura_proveedor_id != cxp.factura_id or linea.moneda_id != cxp.moneda_id
                or linea.monto_propuesto <= 0 or linea.compensacion_id or linea.estado != "PROPUESTA"):
            raise ValidationError("El documento de la línea de aplicación cambió desde la propuesta.")
        _validar_cxp(
            cxp,
            proveedor_id=aplicacion.proveedor_id,
            moneda_id=aplicacion.moneda_id,
            monto=linea.monto_propuesto,
        )
        total += linea.monto_propuesto
    if total != aplicacion.total_propuesto:
        raise ValidationError("El importe de las líneas no coincide con la propuesta.")
    if total > cuenta.saldo:
        raise ValidationError("El saldo actual de la CxC no cubre la propuesta de aplicación completa.")

    for linea in lineas:
        cxp = por_id[linea.cuenta_pagar_id]
        saldo_cxp_antes = cxp.saldo
        saldo_cxc_antes = cuenta.saldo
        clave = f"umpi:{aplicacion.pk}:{linea.pk}"
        comp = proponer_compensacion(
            context=context,
            cuenta_pagar_id=cxp.pk,
            cuenta_cobrar_id=cuenta.pk,
            monto=linea.monto_propuesto,
            tasa_cambio=cxp.tasa_cambio,
            clave_idempotencia=clave,
        )
        if (comp.estado != "PROPUESTA" or comp.cuenta_pagar_id != cxp.pk
                or comp.cuenta_cobrar_id != cuenta.pk or comp.monto != linea.monto_propuesto):
            raise ValidationError("La clave de línea de aplicación pertenece a otra operación.")
        comp = aprobar_compensacion(
            context=context, compensacion_id=comp.pk
        )
        comp = aplicar_compensacion_aprobada(
            context=context, compensacion_id=comp.pk
        )
        cxp.refresh_from_db(fields=["saldo", "estado"])
        cuenta.refresh_from_db(fields=["saldo", "estado"])
        linea.compensacion = comp
        linea.saldo_cxp_antes = saldo_cxp_antes
        linea.saldo_cxp_despues = cxp.saldo
        linea.saldo_cxc_antes = saldo_cxc_antes
        linea.saldo_cxc_despues = cuenta.saldo
        linea.estado = "APLICADA"
        linea.aplicada_en = timezone.now()
        linea.save(update_fields=[
            "compensacion", "saldo_cxp_antes", "saldo_cxp_despues",
            "saldo_cxc_antes", "saldo_cxc_despues", "estado", "aplicada_en",
        ])

    aplicacion.estado = "APLICADA"
    aplicacion.total_aplicado = total
    aplicacion.aplicado_por = context.usuario
    aplicacion.aplicado_en = timezone.now()
    aplicacion.save(update_fields=[
        "estado", "total_aplicado", "aplicado_por", "aplicado_en"
    ])
    _auditar(
        context,
        aplicacion,
        "Compensación a proveedores ejecutada de forma atómica.",
        {"estado": "APLICADA", "lineas": len(lineas), "total": str(total)},
    )
    return aplicacion


@transaction.atomic
def revertir_linea_umpi(*, context, linea_id, motivo):
    _autorizar(context, "revertir")
    if not motivo or not motivo.strip():
        raise ValidationError("El motivo de reversión es obligatorio.")
    aplicacion_id = AplicacionUMPI.objects.filter(
        empresa=context.empresa, lineas__pk=linea_id
    ).values_list("pk", flat=True).get()
    aplicacion = AplicacionUMPI.objects.select_for_update().get(
        pk=aplicacion_id, empresa=context.empresa
    )
    linea = LineaAplicacionUMPI.objects.select_for_update(of=("self",)).select_related("compensacion").get(
        pk=linea_id, aplicacion=aplicacion
    )
    if linea.estado == "REVERSADA":
        return linea
    if linea.estado != "APLICADA" or not linea.compensacion_id:
        raise ValidationError("La línea de aplicación no tiene una aplicación reversible.")
    if (linea.compensacion.empresa_id != context.empresa.pk
            or linea.compensacion.cuenta_pagar_id != linea.cuenta_pagar_id
            or linea.compensacion.cuenta_cobrar_id != aplicacion.cuenta_cobrar_id
            or linea.compensacion.monto != linea.monto_propuesto):
        raise ValidationError("El vínculo de la compensación a proveedores no coincide con la obligación.")
    # Mismo orden que al aplicar: CxC → CxP. La cesión puede haberse registrado después.
    destino = CuentaPorCobrar.objects.select_for_update().get(
        pk=aplicacion.cuenta_cobrar_id, empresa=context.empresa
    )
    _validar_destino(destino)
    CuentaPorPagarEnterprise.objects.select_for_update().get(
        pk=linea.cuenta_pagar_id, empresa=context.empresa, factura_id=linea.factura_proveedor_id,
        proveedor_id=aplicacion.proveedor_id, moneda_id=aplicacion.moneda_id,
    )
    _revertir_compensacion(
        context=context,
        compensacion_id=linea.compensacion_id,
        linea_umpi=linea,
        motivo=motivo.strip(),
    )
    linea.estado = "REVERSADA"
    linea.reversada_en = timezone.now()
    linea.reversada_por = context.usuario
    linea.motivo_reversion = motivo.strip()
    linea.save(update_fields=[
        "estado", "reversada_en", "reversada_por", "motivo_reversion"
    ])
    activas = aplicacion.lineas.filter(estado="APLICADA").aggregate(
        total=models.Sum("monto_propuesto")
    )["total"] or Decimal("0")
    aplicacion.total_aplicado = activas
    aplicacion.estado = "PARCIALMENTE_REVERSADA" if activas else "REVERSADA"
    aplicacion.save(update_fields=["total_aplicado", "estado"])
    _auditar(
        context,
        aplicacion,
        "Línea de aplicación reversada mediante movimiento compensatorio.",
        {"linea_id": linea.pk, "estado": aplicacion.estado, "motivo": motivo.strip()},
    )
    return linea


@transaction.atomic
def anular_propuesta_umpi(*, context, aplicacion_id, motivo):
    _autorizar(context)
    aplicacion = AplicacionUMPI.objects.select_for_update().get(
        pk=aplicacion_id, empresa=context.empresa
    )
    if aplicacion.estado == "ANULADA":
        return aplicacion
    if aplicacion.estado != "PROPUESTA" or not motivo.strip():
        raise ValidationError("Solo una propuesta sin aplicar puede anularse con motivo.")
    aplicacion.estado = "ANULADA"
    aplicacion.save(update_fields=["estado"])
    _auditar(
        context,
        aplicacion,
        "Propuesta de aplicación anulada sin efectos financieros.",
        {"estado": "ANULADA", "motivo": motivo.strip()},
    )
    return aplicacion
