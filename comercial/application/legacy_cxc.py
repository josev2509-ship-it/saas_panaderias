import re
from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone

from auditoria.services import registrar_evento
from catalogos.models import MonedaEmpresa
from comercial.models import Cliente, CuentaPorCobrar, MovimientoCxC
from conduces.models import Factura


def _rnc(valor):return re.sub(r"\D", "", valor or "")


def factura_historica_fiscalmente_emitida(factura):
    if factura.estado != "emitida":return False
    if not factura.es_electronica:return bool(factura.comprobante_id)
    return bool(factura.encf and factura.codigo_seguridad and factura.fecha_firma_digital and factura.url_qr and factura.xml_ecf and (factura.estado_dgii or "").lower() in {"aceptado","aprobado","emitido"})


def resolver_cliente_historico(factura):
    rnc=_rnc(factura.cliente_rnc)
    if not rnc:return None,"Cliente sin RNC verificable."
    candidatos=[c for c in Cliente.objects.filter(empresa=factura.empresa) if _rnc(c.rnc_cedula)==rnc]
    if len(candidatos)==1:return candidatos[0],""
    return None,("Cliente no encontrado por RNC." if not candidatos else "RNC asociado a varios clientes; requiere resolución manual.")


@transaction.atomic
def crear_cxc_factura_historica(*,factura_id,usuario=None,request=None):
    factura=Factura.objects.select_for_update(of=("self",)).select_related("empresa","comprobante").get(pk=factura_id)
    existente=CuentaPorCobrar.objects.filter(factura_historica=factura).first()
    if existente:return existente,False
    if not factura_historica_fiscalmente_emitida(factura):return None,False
    cliente,observacion=resolver_cliente_historico(factura)
    moneda=MonedaEmpresa.objects.filter(empresa=factura.empresa,es_base=True).first()
    if not moneda:observacion=(observacion+" " if observacion else "")+"Empresa sin moneda base configurada."
    dias_credito=getattr(cliente,"dias_credito",0) if cliente else 0
    vencimiento=factura.fecha_factura+timezone.timedelta(days=dias_credito) if dias_credito else None
    cuenta=CuentaPorCobrar.objects.create(empresa=factura.empresa,factura_historica=factura,cliente=cliente,cliente_nombre=factura.cliente_nombre,cliente_rnc=factura.cliente_rnc,moneda=moneda,fecha_emision=factura.fecha_factura,fecha_vencimiento=vencimiento,monto_original=factura.total,saldo=factura.total,estado="PENDIENTE",requiere_revision=bool(observacion),observacion_revision=observacion,creado_por=usuario)
    MovimientoCxC.objects.create(cuenta=cuenta,tipo="CARGO",monto=factura.total,saldo_anterior=Decimal("0"),saldo_posterior=factura.total,referencia=cuenta.numero_documento)
    registrar_evento(empresa=factura.empresa,usuario=usuario,accion="CREAR",modulo="comercial",descripcion=f"CxC creada para factura histórica {factura.pk}",objeto=cuenta,request=request,datos_nuevos={"origen":"TRADICIONAL","factura_id":factura.pk,"saldo":str(cuenta.saldo),"requiere_revision":cuenta.requiere_revision})
    return cuenta,True


@dataclass(frozen=True)
class DiagnosticoConciliacion:
    factura_id:int
    ncf:str
    total:Decimal
    saldo_propuesto:Decimal|None
    estado:str
    motivo:str


def simular_conciliacion_facturas_historicas(*,empresa):
    from contabilidad.models import CuentaPorCobrar as CuentaLegada
    resultados=[]
    for factura in Factura.objects.filter(empresa=empresa).select_related("comprobante"):
        ncf=factura.comprobante.ncf if factura.comprobante_id else ""
        if CuentaPorCobrar.objects.filter(factura_historica=factura).exists():
            resultados.append(DiagnosticoConciliacion(factura.pk,ncf,factura.total,None,"YA_VINCULADA","Ya existe una CxC vinculada."));continue
        if factura.estado!="emitida":
            resultados.append(DiagnosticoConciliacion(factura.pk,ncf,factura.total,None,"NO_ELEGIBLE",f"Factura en estado {factura.estado}."));continue
        if not factura_historica_fiscalmente_emitida(factura):
            resultados.append(DiagnosticoConciliacion(factura.pk,ncf,factura.total,None,"NO_ELEGIBLE","La emisión fiscal electrónica no está confirmada."));continue
        cliente,motivo=resolver_cliente_historico(factura)
        antecedentes=CuentaLegada.objects.filter(cliente__iexact=factura.cliente_nombre)
        if antecedentes.exists():
            resultados.append(DiagnosticoConciliacion(factura.pk,ncf,factura.total,None,"REVISAR_PAGOS","Existen antecedentes financieros textuales sin vínculo inequívoco."));continue
        resultados.append(DiagnosticoConciliacion(factura.pk,ncf,factura.total,factura.total,"PROPUESTA" if cliente else "REVISAR_CLIENTE",motivo))
    return resultados


@transaction.atomic
def cancelar_cxc_factura_historica(*,factura_id,usuario=None,request=None):
    cuenta=CuentaPorCobrar.objects.select_for_update().filter(factura_historica_id=factura_id).first()
    factura=Factura.objects.select_for_update().get(pk=factura_id)
    if not cuenta:return None
    if cuenta.aplicaciones.filter(revertida=False).exists():raise ValidationError("La factura tiene cobros aplicados; reviértalos antes de anular.")
    # La compensación y su reverso serializan contra la misma CxC bloqueada.
    from contabilidad.models import CompensacionP2P
    if CompensacionP2P.objects.filter(cuenta_cobrar_id=cuenta.pk, estado="APLICADA").exists():
        raise ValidationError("Revierta la compensación aplicada antes de anular la factura.")
    if hasattr(cuenta,"cesion_factoring") and cuenta.cesion_factoring.estado not in {"RECHAZADA","CANCELADA"}:raise ValidationError("La factura tiene una cesión de factoring activa.")
    if cuenta.estado=="CANCELADA":return cuenta
    anterior=cuenta.saldo;cuenta.saldo=Decimal("0");cuenta.estado="CANCELADA";cuenta.save(update_fields=["saldo","estado","actualizado_en"])
    if anterior:MovimientoCxC.objects.create(cuenta=cuenta,tipo="REVERSO",monto=anterior,saldo_anterior=anterior,saldo_posterior=0,referencia=f"ANUL:{cuenta.numero_documento}")
    registrar_evento(empresa=factura.empresa,usuario=usuario,accion="ANULAR",modulo="comercial",descripcion=f"CxC cancelada por anulación de factura histórica {factura.pk}",objeto=cuenta,request=request,datos_anteriores={"saldo":str(anterior)},datos_nuevos={"saldo":"0","estado":"CANCELADA"})
    return cuenta
