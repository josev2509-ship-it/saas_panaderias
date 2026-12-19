import hashlib

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from contabilidad.models import AsientoContable
from contabilidad.services import revertir_asiento
from core.application.event_bus import event_bus
from comercial.domain.o2c_full_events import (
    NotaAnulacionAutorizada,
    NotaAnulacionEjecutada,
    NotaAnulacionRechazada,
    NotaAnulacionSolicitada,
)
from comercial.models import (
    CuentaPorCobrar,
    FacturaVenta,
    MovimientoCxC,
    NotaCreditoVenta,
    NotaDebitoVenta,
    SolicitudAnulacionNotaVenta,
)


MODELOS = {"CREDITO": NotaCreditoVenta, "DEBITO": NotaDebitoVenta}


def _permiso(context, codigo):
    if not context.usuario or not context.usuario.has_perm(f"comercial.{codigo}"):
        raise PermissionDenied


def _audit(context, solicitud, descripcion, antes=None, despues=None):
    registrar_evento(
        empresa=context.empresa,
        usuario=context.usuario,
        request=context.request,
        objeto=solicitud,
        modulo="o2c_notas",
        accion=EventoAuditoria.Accion.CAMBIAR_ESTADO,
        descripcion=descripcion,
        datos_anteriores=antes,
        datos_nuevos=despues,
    )


def _emit(context, clase, solicitud, sufijo, payload=None):
    nota=solicitud.nota
    event_bus.publish(clase(
        empresa_id=context.empresa.pk,
        usuario_id=getattr(context.usuario,"pk",None),
        agregado_tipo="comercial.solicitudanulacionnotaventa",
        agregado_id=str(solicitud.pk),
        referencia=nota.numero,
        clave_idempotente=f"nota-anulacion:{solicitud.pk}:{sufijo}",
        payload={"schema_version":1,"empresa_id":context.empresa.pk,"solicitud_id":solicitud.pk,"nota_id":nota.pk,"tipo_nota":solicitud.tipo_nota,**(payload or {})},
    ))


def _nota_bloqueada(*, context, tipo, nota_id):
    modelo=MODELOS.get(tipo)
    if not modelo:raise ValidationError("Tipo de nota inválido.")
    return (
        modelo.objects.select_for_update(of=("self",))
        .select_related("factura__cuenta_cobrar", "comprobante")
        .get(pk=nota_id, empresa=context.empresa)
    )


@transaction.atomic
def solicitar_anulacion_nota(*,context,tipo,nota_id,motivo):
    _permiso(context,"solicitar_anulacion_nota")
    motivo=(motivo or "").strip()
    if not motivo:raise ValidationError("El motivo de anulación es obligatorio.")
    nota=_nota_bloqueada(context=context,tipo=tipo,nota_id=nota_id)
    existente=SolicitudAnulacionNotaVenta.objects.select_for_update().filter(
        empresa=context.empresa,
        **({"nota_credito":nota} if tipo=="CREDITO" else {"nota_debito":nota}),
    ).exclude(estado="RECHAZADA").order_by("-pk").first()
    if existente:return existente
    if nota.estado!="EMITIDA":raise ValidationError("Solo se puede solicitar la anulación de una nota emitida.")
    clave_fuente=context.clave_idempotente or f"{tipo}:{nota.pk}:{motivo}"
    clave=hashlib.sha256(clave_fuente.encode("utf-8")).hexdigest()
    solicitud=SolicitudAnulacionNotaVenta.objects.filter(empresa=context.empresa,clave_idempotencia=clave).first()
    if solicitud:return solicitud
    solicitud=SolicitudAnulacionNotaVenta.objects.create(
        empresa=context.empresa,tipo_nota=tipo,
        nota_credito=nota if tipo=="CREDITO" else None,
        nota_debito=nota if tipo=="DEBITO" else None,
        estado_fiscal="PENDIENTE_GESTION_FISCAL" if nota.ncf else "NO_APLICA",
        motivo=motivo,clave_idempotencia=clave,solicitado_por=context.usuario,creado_por=context.usuario,
    )
    _audit(context,solicitud,"Anulación de nota solicitada.",despues={"estado":"SOLICITADA","estado_fiscal":solicitud.estado_fiscal,"motivo":motivo})
    _emit(context,NotaAnulacionSolicitada,solicitud,"solicitada",{"motivo":motivo,"estado_fiscal":solicitud.estado_fiscal})
    return solicitud


@transaction.atomic
def autorizar_anulacion_nota(*,context,solicitud_id):
    _permiso(context,"autorizar_anulacion_nota")
    solicitud=(
        SolicitudAnulacionNotaVenta.objects.select_for_update(of=("self",))
        .select_related("nota_credito", "nota_debito")
        .get(pk=solicitud_id, empresa=context.empresa)
    )
    if solicitud.estado in {"AUTORIZADA","EJECUTADA"}:return solicitud
    if solicitud.estado!="SOLICITADA":raise ValidationError("La solicitud no está pendiente de autorización.")
    if solicitud.solicitado_por_id==getattr(context.usuario,"pk",None):raise ValidationError("La persona solicitante no puede autorizar la misma anulación.")
    solicitud.estado="AUTORIZADA";solicitud.autorizado_por=context.usuario;solicitud.autorizado_en=timezone.now();solicitud.save(update_fields=["estado","autorizado_por","autorizado_en","actualizado_en"])
    _audit(context,solicitud,"Anulación de nota autorizada.",antes={"estado":"SOLICITADA"},despues={"estado":"AUTORIZADA","autorizado_por_id":context.usuario.pk})
    _emit(context,NotaAnulacionAutorizada,solicitud,"autorizada")
    return solicitud


@transaction.atomic
def rechazar_anulacion_nota(*,context,solicitud_id,motivo):
    _permiso(context,"autorizar_anulacion_nota")
    motivo=(motivo or "").strip()
    if not motivo:raise ValidationError("El motivo de rechazo es obligatorio.")
    solicitud=(
        SolicitudAnulacionNotaVenta.objects.select_for_update(of=("self",))
        .select_related("nota_credito", "nota_debito")
        .get(pk=solicitud_id, empresa=context.empresa)
    )
    if solicitud.estado=="RECHAZADA":return solicitud
    if solicitud.estado!="SOLICITADA":raise ValidationError("La solicitud no puede rechazarse en su estado actual.")
    solicitud.estado="RECHAZADA";solicitud.autorizado_por=context.usuario;solicitud.autorizado_en=timezone.now();solicitud.save(update_fields=["estado","autorizado_por","autorizado_en","actualizado_en"])
    _audit(context,solicitud,"Anulación de nota rechazada.",antes={"estado":"SOLICITADA"},despues={"estado":"RECHAZADA","motivo_rechazo":motivo})
    _emit(context,NotaAnulacionRechazada,solicitud,"rechazada",{"motivo":motivo})
    return solicitud


def _estado_documentos(cuenta):
    if cuenta.saldo==0:return "COBRADA","COBRADA"
    if cuenta.saldo<cuenta.monto_original:return "PARCIAL","PARCIALMENTE_COBRADA"
    return "PENDIENTE","EMITIDA"


@transaction.atomic
def ejecutar_anulacion_nota(*,context,solicitud_id):
    _permiso(context,"ejecutar_anulacion_nota")
    solicitud=(
        SolicitudAnulacionNotaVenta.objects.select_for_update(of=("self",))
        .select_related("nota_credito", "nota_debito")
        .get(pk=solicitud_id, empresa=context.empresa)
    )
    if solicitud.estado=="EJECUTADA":return solicitud
    if solicitud.estado!="AUTORIZADA" or not solicitud.autorizado_por_id:raise ValidationError("La anulación debe estar autorizada antes de ejecutarse.")
    nota=_nota_bloqueada(context=context,tipo=solicitud.tipo_nota,nota_id=solicitud.nota.pk)
    if nota.estado=="ANULADA":raise ValidationError("La nota ya fue anulada por otro proceso.")
    if nota.estado!="EMITIDA":raise ValidationError("Solo se pueden anular notas emitidas.")
    if nota.ncf and solicitud.estado_fiscal!="GESTION_FISCAL_CONFIRMADA":
        raise ValidationError("La gestión fiscal debe estar confirmada antes de revertir CxC y contabilidad.")
    cuenta=CuentaPorCobrar.objects.select_for_update().get(factura_id=nota.factura_id,empresa=context.empresa)
    factura=FacturaVenta.objects.select_for_update().get(pk=nota.factura_id,empresa=context.empresa)
    if solicitud.tipo_nota=="DEBITO" and cuenta.saldo<nota.total:
        raise ValidationError("La nota de débito tiene pagos posteriores; su reversión produciría un saldo a favor.")

    origen="NOTA_CREDITO_VENTA" if solicitud.tipo_nota=="CREDITO" else "NOTA_DEBITO_VENTA"
    asiento=AsientoContable.objects.select_for_update().filter(empresa=context.empresa,origen_tipo=origen,origen_id=str(nota.pk)).first()
    reversa=revertir_asiento(context=context,asiento=asiento,motivo=solicitud.motivo) if asiento else None
    saldo_anterior=cuenta.saldo
    if solicitud.tipo_nota=="CREDITO":
        cuenta.saldo+=nota.total
    else:
        cuenta.saldo-=nota.total;cuenta.monto_original-=nota.total
    cuenta.estado,factura.estado=_estado_documentos(cuenta)
    cuenta.save(update_fields=["saldo","monto_original","estado","actualizado_en"])
    factura.save(update_fields=["estado","actualizado_en"])
    MovimientoCxC.objects.create(cuenta=cuenta,tipo="REVERSO",monto=nota.total,saldo_anterior=saldo_anterior,saldo_posterior=cuenta.saldo,referencia=f"ANUL:{nota.numero}")
    nota.estado="ANULADA";nota.save(update_fields=["estado","actualizado_en"])
    solicitud.estado="EJECUTADA";solicitud.ejecutado_por=context.usuario;solicitud.ejecutado_en=timezone.now();solicitud.asiento_reversion_id=getattr(reversa,"pk",None);solicitud.save(update_fields=["estado","ejecutado_por","ejecutado_en","asiento_reversion_id","actualizado_en"])
    _audit(context,solicitud,"Anulación de nota ejecutada.",antes={"estado":"AUTORIZADA","saldo":str(saldo_anterior)},despues={"estado":"EJECUTADA","saldo":str(cuenta.saldo),"nota_estado":"ANULADA","estado_fiscal":solicitud.estado_fiscal,"asiento_reversion_id":solicitud.asiento_reversion_id})
    _emit(context,NotaAnulacionEjecutada,solicitud,"ejecutada",{"saldo_anterior":str(saldo_anterior),"saldo_posterior":str(cuenta.saldo),"asiento_reversion_id":solicitud.asiento_reversion_id,"estado_fiscal":solicitud.estado_fiscal})
    return solicitud
