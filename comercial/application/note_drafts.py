from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from comercial.application.o2c_full import _calcular_lineas_nota, _num
from comercial.models import (
    DetalleNotaCreditoVenta,
    DetalleNotaDebitoVenta,
    FacturaVenta,
    NotaCreditoVenta,
    NotaDebitoVenta,
)


MODELOS = {
    "CREDITO": (NotaCreditoVenta, DetalleNotaCreditoVenta, "NC"),
    "DEBITO": (NotaDebitoVenta, DetalleNotaDebitoVenta, "ND"),
}


def _permiso(context, tipo, accion):
    nombre = "notacreditoventa" if tipo == "CREDITO" else "notadebitoventa"
    if not context.usuario or not context.usuario.has_perm(f"comercial.{accion}_{nombre}"):
        raise PermissionDenied


@transaction.atomic
def guardar_borrador_electronico(
    *, context, tipo, factura_id, motivo, modalidad, lineas, nota_id=None
):
    if tipo not in MODELOS or modalidad not in {"COMERCIAL", "GUBERNAMENTAL"}:
        raise ValidationError("Tipo o modalidad de nota inválido.")
    if not (motivo or "").strip():
        raise ValidationError("El motivo es obligatorio.")
    _permiso(context, tipo, "change" if nota_id else "add")
    factura = (
        FacturaVenta.objects.select_for_update(of=("self",))
        .prefetch_related("detalles")
        .get(pk=factura_id, empresa=context.empresa, cliente__empresa=context.empresa)
    )
    if not factura.ncf.upper().startswith("E"):
        raise ValidationError("El borrador electrónico requiere una factura con e-NCF.")
    calculadas, exento, gravado, impuesto, total = _calcular_lineas_nota(factura, lineas)
    Modelo, Detalle, prefijo = MODELOS[tipo]
    if nota_id:
        nota = Modelo.objects.select_for_update().get(
            pk=nota_id, empresa=context.empresa, factura=factura
        )
        if nota.estado != "BORRADOR" or nota.ncf or nota.comprobante_id:
            raise ValidationError("Solo se editan borradores sin efectos fiscales.")
        nota.detalles.all().delete()
        accion = "Borrador electrónico actualizado."
    else:
        nota = Modelo(
            empresa=context.empresa,
            numero=_num(context, prefijo),
            factura=factura,
            moneda=factura.moneda,
            tasa_cambio=factura.tasa_cambio,
            dimensiones=factura.dimensiones,
            ncf_modificado=factura.ncf,
            estado="BORRADOR",
            creado_por=context.usuario,
        )
        accion = "Borrador electrónico creado."
    nota.modalidad = modalidad
    nota.motivo = motivo.strip()
    nota.subtotal_exento = exento
    nota.subtotal_gravado = gravado
    nota.impuesto = impuesto
    nota.total = total
    nota.save()
    for item in calculadas:
        Detalle.objects.create(
            nota=nota,
            detalle_factura=item["detalle"],
            descripcion=item["detalle"].descripcion,
            cantidad=item["cantidad"],
            precio_unitario=item["precio"],
            subtotal_exento=item["exento"],
            subtotal_gravado=item["gravado"],
            impuesto=item["impuesto"],
            monto=item["total"],
        )
    registrar_evento(
        empresa=context.empresa,
        usuario=context.usuario,
        request=context.request,
        objeto=nota,
        modulo="o2c_notas",
        accion=EventoAuditoria.Accion.OTRO,
        descripcion=accion,
        datos_nuevos={"estado": "BORRADOR", "total": str(total)},
    )
    return nota
