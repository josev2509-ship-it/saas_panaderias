from dataclasses import replace
from decimal import Decimal
import hashlib
from uuid import uuid4
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from core.application.event_bus import event_bus
from core.application.numbering import obtener_siguiente_numero
from inventario.engine import InventoryEngine
from comercial.models import *
from comercial.domain.o2c_full_events import *

def _perm(c,p):
    if not c.usuario or not c.usuario.has_perm(f"comercial.{p}"):raise PermissionDenied
def _num(c,t):return obtener_siguiente_numero(empresa=c.empresa,tipo_documento=t,usuario=c.usuario,context=replace(c,clave_idempotente=f"{c.clave_idempotente or c.identificador_solicitud}:{t}:{uuid4().hex}"))
def _audit(c,o,d,b=None,a=None):registrar_evento(empresa=c.empresa,usuario=c.usuario,request=c.request,objeto=o,modulo="o2c",accion=EventoAuditoria.Accion.OTRO,descripcion=d,datos_anteriores=b,datos_nuevos=a)
def _emit(c,cls,o,suffix,p=None):event_bus.publish(cls(empresa_id=c.empresa.pk,usuario_id=getattr(c.usuario,"pk",None),agregado_tipo=f"comercial.{o.__class__.__name__}",agregado_id=str(o.pk),referencia=getattr(o,"numero",str(o.pk)),clave_idempotente=f"{c.identificador_solicitud}:{suffix}:{o.pk}"[:180],payload={"schema_version":1,"empresa_id":c.empresa.pk,"aggregate_id":o.pk,**(p or {})}))
def _hist(model,obj,usuario,a,n):model.objects.create(**{model._meta.fields[1].name:obj,"estado_anterior":a,"estado_nuevo":n,"usuario":usuario})

def consultar_disponibilidad(*,context,pedido):
    if pedido.empresa_id!=context.empresa.pk:raise ValidationError("Pedido de otra empresa.")
    return [{**InventoryEngine.commercial_availability(context=context,producto=d.producto,cantidad=d.cantidad),"detalle_id":d.pk,"cantidad":d.cantidad} for d in pedido.detalles.select_related("producto")]
consultar_atp=consultar_disponibilidad

@transaction.atomic
def crear_reserva_desde_pedido(*,context,pedido_id,expira_en=None):
    _perm(context,"gestionar_reserva_comercial");p=Pedido.objects.select_for_update().get(pk=pedido_id,empresa=context.empresa,estado__in=[Pedido.Estado.APROBADO,Pedido.Estado.PROGRAMADO]);obj=ReservaComercial.objects.filter(pedido=p).first()
    if obj:return obj
    obj=ReservaComercial.objects.create(empresa=context.empresa,numero=_num(context,"RESC"),pedido=p,estado="PENDIENTE",expira_en=expira_en,creado_por=context.usuario)
    for d in p.detalles.all():DetalleReservaComercial.objects.create(reserva=obj,detalle_pedido=d,producto=d.producto,cantidad_solicitada=d.cantidad)
    HistorialReservaComercial.objects.create(reserva=obj,estado_anterior="",estado_nuevo=obj.estado,usuario=context.usuario);_audit(context,obj,"Reserva comercial creada.");_emit(context,ReservaComercialCreada,obj,"creada");return obj
@transaction.atomic
def reservar_inventario(*,context,reserva_id,permitir_parcial=True):
    _perm(context,"gestionar_reserva_comercial");r=ReservaComercial.objects.select_for_update().get(pk=reserva_id,empresa=context.empresa)
    for d in list(r.detalles.filter(cantidad_reservada=0)):InventoryEngine.reserve_commercial(context=context,detalle=d)
    solicitada=r.pedido.detalles.aggregate(v=Sum("cantidad"))["v"] or 0;reservada=r.detalles.aggregate(v=Sum("cantidad_reservada"))["v"] or 0
    anterior=r.estado;r.estado="COMPLETA" if reservada>=solicitada else "PARCIAL"
    if r.estado=="PARCIAL" and not permitir_parcial:raise ValidationError("Inventario insuficiente y la reserva parcial no está permitida.")
    r.save(update_fields=["estado","actualizado_en"]);HistorialReservaComercial.objects.create(reserva=r,estado_anterior=anterior,estado_nuevo=r.estado,usuario=context.usuario);_audit(context,r,"Inventario reservado.",a={"reservada":str(reservada)});_emit(context,ReservaComercialCompletada,r,"reservada",{"estado":r.estado});return r
completar_reserva=reservar_inventario
@transaction.atomic
def liberar_reserva(*,context,reserva_id,estado="LIBERADA",motivo=""):
    _perm(context,"gestionar_reserva_comercial");r=ReservaComercial.objects.select_for_update().get(pk=reserva_id,empresa=context.empresa);anterior=r.estado;InventoryEngine.release_commercial(context=context,reserva=r);r.estado=estado;r.motivo=motivo;r.save(update_fields=["estado","motivo","actualizado_en"]);HistorialReservaComercial.objects.create(reserva=r,estado_anterior=anterior,estado_nuevo=estado,usuario=context.usuario);_audit(context,r,f"Reserva {estado.lower()}.");_emit(context,{"LIBERADA":ReservaComercialLiberada,"EXPIRADA":ReservaComercialExpirada,"CANCELADA":ReservaComercialCancelada}[estado],r,estado.lower());return r
def expirar_reserva(*,context,reserva_id):return liberar_reserva(context=context,reserva_id=reserva_id,estado="EXPIRADA")
def cancelar_reserva(*,context,reserva_id,motivo):return liberar_reserva(context=context,reserva_id=reserva_id,estado="CANCELADA",motivo=motivo)
def recalcular_reserva(*,context,reserva_id):return reservar_inventario(context=context,reserva_id=reserva_id)

@transaction.atomic
def crear_preparacion(*,context,reserva_id):
    _perm(context,"gestionar_preparacion_o2c");r=ReservaComercial.objects.select_for_update().get(pk=reserva_id,empresa=context.empresa,estado="COMPLETA");obj=PreparacionPedido.objects.filter(reserva=r).first()
    if obj:return obj
    obj=PreparacionPedido.objects.create(empresa=context.empresa,numero=_num(context,"PREP"),pedido=r.pedido,reserva=r,creado_por=context.usuario)
    for d in r.detalles.all():DetallePreparacionPedido.objects.create(preparacion=obj,detalle_reserva=d)
    _audit(context,obj,"Preparación creada.");_emit(context,PreparacionCreada,obj,"creada");return obj
@transaction.atomic
def iniciar_preparacion(*,context,pk):
    o=PreparacionPedido.objects.select_for_update().get(pk=pk,empresa=context.empresa,estado="PENDIENTE");o.estado="EN_PROCESO";o.operador=context.usuario;o.save();_emit(context,PreparacionIniciada,o,"iniciada");return o
@transaction.atomic
def validar_preparacion(*,context,pk):
    o=PreparacionPedido.objects.select_for_update().get(pk=pk,empresa=context.empresa,estado__in=["EN_PROCESO","PREPARADA"])
    for d in o.detalles.all():d.cantidad_preparada=d.detalle_reserva.cantidad_reservada;d.diferencia=0;d.save()
    o.estado="VALIDADA";o.save();_audit(context,o,"Preparación validada.");_emit(context,PreparacionValidada,o,"validada");return o
@transaction.atomic
def generar_picking(*,context,preparacion_id):
    _perm(context,"gestionar_picking_o2c");p=PreparacionPedido.objects.get(pk=preparacion_id,empresa=context.empresa,estado="VALIDADA");o=TareaPicking.objects.filter(preparacion=p).first()
    if o:return o
    o=TareaPicking.objects.create(empresa=context.empresa,preparacion=p,creado_por=context.usuario)
    for d in p.detalles.all():DetallePicking.objects.create(picking=o,detalle_preparacion=d,lote=d.detalle_reserva.lote)
    _emit(context,PickingCreado,o,"creado");return o
@transaction.atomic
def completar_picking(*,context,pk):
    o=TareaPicking.objects.select_for_update().get(pk=pk,empresa=context.empresa);o.operador=context.usuario
    for d in o.detalles.all():d.cantidad=d.detalle_preparacion.cantidad_preparada;d.save()
    o.estado="VALIDADA";o.save();_audit(context,o,"Picking validado.");_emit(context,PickingValidado,o,"validado");return o
@transaction.atomic
def crear_packing(*,context,picking_id):
    _perm(context,"gestionar_packing_o2c");p=TareaPicking.objects.get(pk=picking_id,empresa=context.empresa,estado="VALIDADA");o=PackingPedido.objects.filter(picking=p).first()
    if o:return o
    o=PackingPedido.objects.create(empresa=context.empresa,pedido=p.preparacion.pedido,picking=p,creado_por=context.usuario);_emit(context,PackingCreado,o,"creado");return o
@transaction.atomic
def sellar_packing(*,context,pk,peso=0):
    o=PackingPedido.objects.select_for_update().get(pk=pk,empresa=context.empresa);paquete,_=PaquetePedido.objects.get_or_create(packing=o,codigo=f"PK-{o.pk}-1",defaults={"peso":peso,"sellado":True})
    for d in o.picking.detalles.all():DetallePaquetePedido.objects.get_or_create(paquete=paquete,detalle_picking=d,defaults={"cantidad":d.cantidad})
    o.estado="SELLADO";o.bultos=o.paquetes.count();o.peso_total=sum((p.peso for p in o.paquetes.all()),Decimal(0));o.save();_audit(context,o,"Packing sellado.");_emit(context,PackingSellado,o,"sellado");return o

@transaction.atomic
def crear_despacho(*,context,packing_ids,fecha=None):
    _perm(context,"gestionar_despacho_o2c");packings=list(PackingPedido.objects.select_for_update().filter(pk__in=packing_ids,empresa=context.empresa,estado="SELLADO"));
    if not packings:raise ValidationError("No hay packing válido.")
    o=DespachoComercial.objects.create(empresa=context.empresa,numero=_num(context,"DES"),fecha=fecha or timezone.localdate(),estado="LISTO",creado_por=context.usuario)
    for p in packings:DetalleDespachoComercial.objects.create(despacho=o,pedido=p.pedido,packing=p)
    _audit(context,o,"Despacho creado.");_emit(context,DespachoCreado,o,"creado");return o
@transaction.atomic
def autorizar_despacho(*,context,pk):
    _perm(context,"autorizar_salida_o2c");o=DespachoComercial.objects.select_for_update().get(pk=pk,empresa=context.empresa,estado="LISTO")
    for d in o.detalles.all():InventoryEngine.confirm_commercial_outbound(context=replace(context,clave_idempotente=f"salida:{o.pk}:{d.pk}"),reserva=d.pedido.reserva_comercial,referencia=o.numero);d.pedido.reserva_comercial.estado="CONSUMIDA";d.pedido.reserva_comercial.save(update_fields=["estado"])
    o.estado="DESPACHADO";o.save();_audit(context,o,"Salida autorizada.");_emit(context,DespachoAutorizado,o,"autorizado");return o

@transaction.atomic
def emitir_conduce(*,context,despacho_id):
    _perm(context,"emitir_conduce_o2c");d=DespachoComercial.objects.get(pk=despacho_id,empresa=context.empresa,estado__in=["DESPACHADO","EN_RUTA"]);o=ConduceComercial.objects.filter(despacho=d).first()
    if o:return o
    o=ConduceComercial.objects.create(empresa=context.empresa,numero=_num(context,"COND"),despacho=d,estado="EMITIDO",emitido_en=timezone.now(),qr_token=hashlib.sha256(f"{d.pk}:{d.numero}".encode()).hexdigest(),creado_por=context.usuario)
    for x in d.detalles.select_related("pedido"):
        for l in x.pedido.detalles.all():DetalleConduceComercial.objects.create(conduce=o,detalle_pedido=l,descripcion=l.descripcion,cantidad=l.cantidad,unidad=l.unidad_medida)
    _audit(context,o,"Conduce canónico emitido.");_emit(context,ConduceComercialEmitido,o,"emitido");return o
@transaction.atomic
def confirmar_entrega(*,context,conduce_id,receptor):
    _perm(context,"gestionar_entrega_o2c");c=ConduceComercial.objects.select_for_update().get(pk=conduce_id,empresa=context.empresa,estado__in=["EMITIDO","EN_RUTA"]);o=EntregaComercial.objects.filter(conduce=c).first() or EntregaComercial.objects.create(empresa=context.empresa,numero=_num(context,"ENT"),conduce=c,creado_por=context.usuario)
    for d in c.detalles.all():DetalleEntregaComercial.objects.get_or_create(entrega=o,detalle_conduce=d,defaults={"cantidad_entregada":d.cantidad})
    o.estado="ENTREGADA";o.receptor=receptor;o.confirmada_en=timezone.now();o.save();c.estado="ENTREGADO";c.save();_audit(context,o,"Entrega confirmada.");_emit(context,EntregaConfirmada,o,"confirmada");return o

@transaction.atomic
def crear_factura_desde_entrega(*,context,entrega_id,vence_el,ncf=""):
    e=EntregaComercial.objects.get(pk=entrega_id,empresa=context.empresa,estado="ENTREGADA");pedido=e.conduce.despacho.detalles.first().pedido;existente=FacturaVenta.objects.filter(empresa=context.empresa,entrega=e,estado__in=["EMITIDA","PARCIALMENTE_COBRADA","COBRADA"]).first()
    if existente:return existente
    moneda=pedido.cliente.moneda_comercial;f=FacturaVenta.objects.create(empresa=context.empresa,numero=_num(context,"FACV"),cliente=pedido.cliente,pedido=pedido,entrega=e,moneda=moneda,fecha=timezone.localdate(),vence_el=vence_el,ncf=ncf,creado_por=context.usuario)
    for d in pedido.detalles.all():DetalleFacturaVenta.objects.create(factura=f,detalle_pedido=d,descripcion=d.descripcion,cantidad=d.cantidad,precio=d.precio_unitario,descuento=d.monto_descuento,impuesto=d.monto_impuesto,total=d.total,snapshot={"pedido":pedido.numero,"producto_id":d.producto_id})
    f.subtotal=sum((d.subtotal for d in pedido.detalles.all()),Decimal(0));f.descuento=pedido.descuento_total;f.impuesto=pedido.impuesto_total;f.total=pedido.total;f.save();_audit(context,f,"Factura de venta creada.");_emit(context,FacturaVentaCreada,f,"creada");return f
@transaction.atomic
def emitir_factura(*,context,pk):
    _perm(context,"emitir_factura_venta");f=FacturaVenta.objects.select_for_update().get(pk=pk,empresa=context.empresa,estado="BORRADOR")
    if f.total<=0:raise ValidationError("La factura debe tener total positivo.")
    f.estado="EMITIDA";f.save();HistorialFacturaVenta.objects.create(factura=f,estado_anterior="BORRADOR",estado_nuevo="EMITIDA",usuario=context.usuario);c=CuentaPorCobrar.objects.create(empresa=context.empresa,factura=f,cliente=f.cliente,moneda=f.moneda,fecha_emision=f.fecha,fecha_vencimiento=f.vence_el,monto_original=f.total,saldo=f.total,creado_por=context.usuario);MovimientoCxC.objects.create(cuenta=c,tipo="CARGO",monto=f.total,saldo_anterior=0,saldo_posterior=f.total,referencia=f.numero);_audit(context,f,"Factura emitida y CxC creada.");_emit(context,FacturaVentaEmitida,f,"emitida");_emit(context,CuentaPorCobrarCreada,c,"creada");return f

def _aging(c,hoy=None):
    if not c.fecha_vencimiento:return "SIN_FECHA"
    dias=((hoy or timezone.localdate())-c.fecha_vencimiento).days
    return "CORRIENTE" if dias<=0 else "1_30" if dias<=30 else "31_60" if dias<=60 else "61_90" if dias<=90 else "91_120" if dias<=120 else "MAS_120"
@transaction.atomic
def actualizar_aging_cuenta(*,context,cuenta_id):
    c=CuentaPorCobrar.objects.select_for_update().get(pk=cuenta_id,empresa=context.empresa);c.bucket_aging=_aging(c)
    if c.saldo>0 and c.fecha_vencimiento and c.fecha_vencimiento<timezone.localdate():c.estado="EN_MORA"
    c.save();return c
@transaction.atomic
def registrar_cobro(*,context,cliente,moneda,monto,metodo,fecha=None,referencia="",tasa_cambio=None,dimensiones=None):
    _perm(context,"registrar_cobro");
    if cliente.empresa_id!=context.empresa.pk or moneda.empresa_id!=context.empresa.pk:raise ValidationError("Datos de otra empresa.")
    tasa=Decimal(str(tasa_cambio if tasa_cambio is not None else (1 if moneda.es_base else 0)))
    if tasa<=0:raise ValidationError("La tasa del cobro debe ser positiva.")
    o=ReciboCobro.objects.create(empresa=context.empresa,numero=_num(context,"REC"),cliente=cliente,moneda=moneda,tasa_cambio=tasa,dimensiones=dimensiones or {},fecha=fecha or timezone.localdate(),metodo=metodo,monto=monto,referencia=referencia,estado="REGISTRADO",creado_por=context.usuario);_audit(context,o,"Cobro registrado.");_emit(context,CobroRegistrado,o,"registrado");return o
@transaction.atomic
def aplicar_cobro(*,context,recibo_id,cuenta_id,monto,monto_cuenta=None):
    recibo_cliente_id=ReciboCobro.objects.values_list("cliente_id",flat=True).get(pk=recibo_id,empresa=context.empresa)
    c=(CuentaPorCobrar.objects.select_for_update(of=("self",)).select_related("factura").get(pk=cuenta_id,empresa=context.empresa,cliente_id=recibo_cliente_id))
    r=ReciboCobro.objects.select_for_update().get(pk=recibo_id,empresa=context.empresa)
    if r.estado not in {"REGISTRADO","PARCIALMENTE_APLICADO"}:raise ValidationError("El cobro no admite nuevas aplicaciones.")
    cobrado=Decimal(str(monto));aplicado=Decimal(str(monto_cuenta if monto_cuenta is not None else monto));tf=Decimal(str(c.factura.tasa_cambio if c.factura_id else 1));tc=Decimal(str(r.tasa_cambio));diferencia=(cobrado*tc-aplicado*tf).quantize(Decimal("0.01"))
    if cobrado<=0 or aplicado<=0 or aplicado>c.saldo or r.monto_aplicado+cobrado>r.monto:raise ValidationError("Aplicación de cobro inválida.")
    if aplicado<=0 or aplicado>c.saldo:raise ValidationError("El monto aplicado excede el saldo pendiente.")
    anterior=c.saldo;c.saldo-=aplicado;c.estado="COBRADA" if c.saldo==0 else "PARCIAL";c.save(update_fields=["saldo","estado","actualizado_en"]);AplicacionCobro.objects.create(recibo=r,cuenta=c,monto=aplicado,monto_moneda_cobro=cobrado,tasa_factura=tf,tasa_cobro=tc,diferencia_cambiaria=diferencia);MovimientoCxC.objects.create(cuenta=c,tipo="COBRO",monto=aplicado,saldo_anterior=anterior,saldo_posterior=c.saldo,referencia=r.numero);r.monto_aplicado+=cobrado;r.estado="APLICADO" if r.monto_aplicado==r.monto else "PARCIALMENTE_APLICADO";r.save(update_fields=["monto_aplicado","estado","actualizado_en"])
    if c.factura_id:c.factura.estado="COBRADA" if c.saldo==0 else "PARCIALMENTE_COBRADA";c.factura.save(update_fields=["estado","actualizado_en"])
    _audit(context,r,"Cobro aplicado.");_emit(context,CobroAplicado,r,f"aplicado-{c.pk}",{"cuenta_id":c.pk,"monto_cuenta":str(aplicado),"monto_cobro":str(cobrado),"tasa_factura":str(tf),"tasa_cobro":str(tc),"diferencia_cambiaria":str(diferencia)});return c

@transaction.atomic
def solicitar_factoring(*,context,cuenta_id,factor="",entidad_factor_id=None,porcentaje=0,monto=None,modalidad_anticipo="PORCENTAJE",monto_anticipo=None,identificacion_factor="",contacto_factor="",referencia_contrato=""):
    _perm(context,"gestionar_factoring_o2c");c=CuentaPorCobrar.objects.select_for_update(of=("self",)).select_related("factura","factura_historica").get(pk=cuenta_id,empresa=context.empresa)
    if (c.documento.empresa_id != context.empresa.pk or c.cliente_id and c.cliente.empresa_id != context.empresa.pk
            or c.moneda_id and c.moneda.empresa_id != context.empresa.pk):
        raise ValidationError("La cuenta no corresponde a la empresa activa.")
    if CesionFactoring.objects.filter(cuenta=c).exists():raise ValidationError("La cuenta ya tiene una cesión de factoring.")
    # El cliente, el proveedor de materiales y el cesionario no son intercambiables.
    if entidad_factor_id is not None:
        if not str(entidad_factor_id).isascii() or not str(entidad_factor_id).isdigit() or len(str(entidad_factor_id)) > 18:
            raise ValidationError("Entidad de factoring inválida.")
        try:
            entidad = EntidadFactoring.objects.select_for_update().get(
                pk=entidad_factor_id, empresa=context.empresa, activa=True,
            )
        except (ValueError, TypeError, OverflowError, EntidadFactoring.DoesNotExist):
            raise ValidationError("Seleccione una entidad de factoring activa de su empresa.")
        if entidad.proveedor_id:
            entidad.validar_tenant("proveedor")
        factor, identificacion_factor, contacto_factor = entidad.nombre, entidad.identificacion, entidad.contacto
    else:
        # Alta directa del contrato original. Nunca inferir el proveedor por RNC o nombre.
        factor = (factor or "").strip()
        if not factor or len(factor) > 180:
            raise ValidationError("Indique la entidad de factoring.")
        if EntidadFactoring.objects.filter(empresa=context.empresa, nombre__iexact=factor).exclude(nombre=factor).exists():
            raise ValidationError("Seleccione la entidad ya registrada en el catálogo.")
        entidad, creada = EntidadFactoring.objects.get_or_create(
            empresa=context.empresa, nombre=factor,
            defaults=dict(identificacion=identificacion_factor, contacto=contacto_factor, creado_por=context.usuario),
        )
        if not creada:
            entidad = EntidadFactoring.objects.select_for_update().get(pk=entidad.pk, empresa=context.empresa)
            if (not entidad.activa or entidad.identificacion != identificacion_factor
                    or entidad.contacto != contacto_factor):
                raise ValidationError("Entidad ya registrada: revise los datos y seleccione una entidad activa.")
            entidad.validar_tenant("proveedor")
    cedido=Decimal(str(monto if monto is not None else c.saldo))
    if not c.cliente_id or not c.moneda_id:raise ValidationError("La CxC requiere cliente y moneda confirmados antes de cederse.")
    if cedido<=0 or cedido>c.saldo:raise ValidationError("Monto de factoring inválido.")
    porcentaje=Decimal(str(porcentaje or 0));anticipo=Decimal(str(monto_anticipo or 0)) if modalidad_anticipo=="MONTO_FIJO" else (cedido*porcentaje/Decimal("100")).quantize(Decimal("0.01"))
    if modalidad_anticipo not in {"PORCENTAJE","MONTO_FIJO"} or anticipo<0 or anticipo>cedido:raise ValidationError("Anticipo de factoring inválido.")
    porcentaje_equivalente=(anticipo/cedido*100).quantize(Decimal("0.01")) if cedido else Decimal("0")
    tasa=c.factura.tasa_cambio if c.factura_id else Decimal("1");dimensiones=c.factura.dimensiones if c.factura_id else {}
    o=CesionFactoring.objects.create(empresa=context.empresa,numero=_num(context,"FACT"),cuenta=c,entidad_factor=entidad,factor=factor,identificacion_factor=identificacion_factor,contacto_factor=contacto_factor,referencia_contrato=referencia_contrato,modalidad_anticipo=modalidad_anticipo,base_anticipo=cedido,monto_anticipo_acordado=anticipo,porcentaje_anticipo=porcentaje_equivalente,monto_cedido=cedido,saldo_pendiente=cedido,moneda=c.moneda,tasa_cambio=tasa,dimensiones=dimensiones,estado="SOLICITADA",creado_por=context.usuario);_audit(context,o,"Cesión factoring solicitada.");_emit(context,CesionFactoringSolicitada,o,"solicitada");return o

@transaction.atomic
def registrar_movimiento_factoring(*,context,cesion_id,tipo,monto,referencia="",fecha_efectiva=None,observaciones="",medio="TRANSFERENCIA",monto_anticipo=None,monto_remanente=None,monto_reserva=None,monto_no_aplicado=None,tasa_cambio=None):
    from comercial.application.factoring_settlement import registrar_movimiento_factoring as registrar
    return registrar(context=context,cesion_id=cesion_id,tipo=tipo,monto=monto,referencia=referencia,fecha_efectiva=fecha_efectiva,observaciones=observaciones,medio=medio,monto_anticipo=monto_anticipo,monto_remanente=monto_remanente,monto_reserva=monto_reserva,monto_no_aplicado=monto_no_aplicado,tasa_cambio=tasa_cambio)

def _reservar_ncf_nota(*, factura, tipo, modalidad):
    """Reserva el NCF correcto; el diseño del documento no altera su tipo fiscal."""
    from conduces.models import ComprobanteFiscal
    if not factura.ncf:
        if modalidad == "GUBERNAMENTAL":
            raise ValidationError("La factura gubernamental debe tener un NCF original.")
        return None
    if factura.ncf.upper().startswith("E"):
        raise ValidationError("El ajuste electrónico solo puede guardarse como borrador.")
    tipo_ncf = "B04" if tipo == "CREDITO" else "B03"
    comprobante = ComprobanteFiscal.objects.select_for_update().filter(
        empresa=factura.empresa, tipo=tipo_ncf, usado=False,
        fecha_validez__gte=timezone.localdate(),
    ).order_by("ncf").first()
    if not comprobante:
        raise ValidationError(f"No existe un NCF {tipo_ncf} vigente y disponible.")
    comprobante.usado=True;comprobante.fecha_uso=timezone.localdate();comprobante.save(update_fields=["usado","fecha_uso"])
    return comprobante

def _calcular_lineas_nota(factura, lineas):
    resultado=[];exento=Decimal("0");gravado=Decimal("0");impuesto=Decimal("0")
    detalles={d.pk:d for d in factura.detalles.all()}
    for linea in lineas:
        detalle=detalles.get(int(linea["detalle_id"]));cantidad=Decimal(str(linea["cantidad"]))
        if not detalle or cantidad<=0 or cantidad>detalle.cantidad:raise ValidationError("Producto o cantidad de nota inválido.")
        proporcion=cantidad/detalle.cantidad;total=(detalle.total*proporcion).quantize(Decimal("0.01"));tax=(detalle.impuesto*proporcion).quantize(Decimal("0.01"));base=total-tax
        base_exenta=base if tax==0 else Decimal("0");base_gravada=base if tax else Decimal("0")
        resultado.append({"detalle":detalle,"cantidad":cantidad,"precio":detalle.precio,"exento":base_exenta,"gravado":base_gravada,"impuesto":tax,"total":total})
        exento+=base_exenta;gravado+=base_gravada;impuesto+=tax
    if not resultado:raise ValidationError("Seleccione al menos un producto.")
    return resultado,exento,gravado,impuesto,exento+gravado+impuesto

@transaction.atomic
def emitir_nota_venta(*,context,tipo,factura_id,motivo,modalidad="COMERCIAL",lineas=None,monto=None,ncf=""):
    if tipo not in {"CREDITO","DEBITO"} or modalidad not in {"COMERCIAL","GUBERNAMENTAL"}:raise ValidationError("Tipo o modalidad de nota inválido.")
    if not motivo or not motivo.strip():raise ValidationError("El motivo es obligatorio.")
    FacturaVenta.objects.only("pk").get(pk=factura_id,empresa=context.empresa)
    c=CuentaPorCobrar.objects.select_for_update().get(factura_id=factura_id,empresa=context.empresa)
    f=FacturaVenta.objects.select_for_update().get(pk=factura_id,empresa=context.empresa)
    if f.ncf.upper().startswith("E") or (ncf or "").strip().upper().startswith(("E33", "E34")):
        raise ValidationError("El ajuste electrónico solo puede guardarse como borrador.")
    if f.estado in {"BORRADOR","ANULADA"}:raise ValidationError("La factura no admite notas.")
    if f.estado=="CEDIDA_FACTORING" or CesionFactoring.objects.filter(cuenta=c).exclude(estado__in=["RECHAZADA","CANCELADA"]).exists():raise ValidationError("La factura tiene una cesión de factoring activa y no admite notas.")
    if lineas:
        calculadas,exento,gravado,impuesto,total=_calcular_lineas_nota(f,lineas)
    else:
        total=Decimal(str(monto));calculadas=[];exento=total;gravado=impuesto=Decimal("0")
    if total<=0:raise ValidationError("El monto de la nota debe ser positivo.")
    if modalidad=="GUBERNAMENTAL" and not f.ncf:raise ValidationError("La factura gubernamental debe tener un NCF original.")
    clave_operacion=context.clave_idempotente or context.identificador_solicitud
    payload=f"{tipo}|{factura_id}|{modalidad}|{motivo.strip()}|{total}|{[(x.get('detalle_id'),str(x.get('cantidad'))) for x in (lineas or [])]}|{clave_operacion}"
    clave=hashlib.sha256(payload.encode("utf-8")).hexdigest();Modelo=NotaCreditoVenta if tipo=="CREDITO" else NotaDebitoVenta;Detalle=DetalleNotaCreditoVenta if tipo=="CREDITO" else DetalleNotaDebitoVenta
    existente=Modelo.objects.filter(empresa=context.empresa,clave_idempotencia=clave).first()
    if existente:return existente
    if tipo=="CREDITO" and total>c.saldo:raise ValidationError("La nota de crédito excede el saldo pendiente.")
    # Los flujos detallados nuevos siempre administran el NCF. La ruta heredada
    # de ajuste global (sin líneas) conserva compatibilidad y no inventa un NCF.
    comprobante=_reservar_ncf_nota(factura=f,tipo=tipo,modalidad=modalidad) if f.ncf and (lineas or modalidad=="GUBERNAMENTAL") else None
    ncf_final=comprobante.ncf if comprobante else ""
    n=Modelo.objects.create(empresa=context.empresa,numero=_num(context,"NC" if tipo=="CREDITO" else "ND"),factura=f,moneda=f.moneda,tasa_cambio=f.tasa_cambio,dimensiones=f.dimensiones,fecha=timezone.localdate(),modalidad=modalidad,motivo=motivo.strip(),comprobante=comprobante,ncf=ncf_final,ncf_modificado=f.ncf,clave_idempotencia=clave,estado="EMITIDA",subtotal_exento=exento,subtotal_gravado=gravado,impuesto=impuesto,total=total,creado_por=context.usuario)
    if calculadas:
        for x in calculadas:Detalle.objects.create(nota=n,detalle_factura=x["detalle"],descripcion=x["detalle"].descripcion,cantidad=x["cantidad"],precio_unitario=x["precio"],subtotal_exento=x["exento"],subtotal_gravado=x["gravado"],impuesto=x["impuesto"],monto=x["total"])
    else:Detalle.objects.create(nota=n,descripcion=motivo,cantidad=1,precio_unitario=total,subtotal_exento=total,monto=total)
    anterior=c.saldo
    if tipo=="CREDITO":
        c.saldo-=total;c.estado="COBRADA" if c.saldo==0 else "PARCIAL";f.estado="NOTA_CREDITO_TOTAL" if c.saldo==0 else "NOTA_CREDITO_PARCIAL";cuenta_campos=["saldo","estado","actualizado_en"]
    else:
        c.saldo+=total;c.monto_original+=total;c.estado="PENDIENTE" if anterior==0 else c.estado;cuenta_campos=["saldo","monto_original","estado","actualizado_en"]
    c.save(update_fields=cuenta_campos);f.save(update_fields=["estado","actualizado_en"]);MovimientoCxC.objects.create(cuenta=c,tipo=f"NOTA_{tipo}",monto=total,saldo_anterior=anterior,saldo_posterior=c.saldo,referencia=n.numero)
    # Las notas tradicionales se archivan una vez, NO al consultar un histórico.
    if ncf_final.startswith(("B03", "B04")) or not (ncf_final or f.ncf):
        from comercial.application.note_archive import archivar_original
        archivar_original(nota=n, empresa=context.empresa, tipo=tipo.lower())
    _audit(context,n,f"Nota de {tipo.lower()} emitida.");_emit(context,NotaCreditoEmitida if tipo=="CREDITO" else NotaDebitoEmitida,n,"emitida",{"monto":str(total)});return n

def emitir_nota_credito(*,context,factura_id,monto,motivo,ncf="",modalidad="COMERCIAL",lineas=None):
    return emitir_nota_venta(context=context,tipo="CREDITO",factura_id=factura_id,monto=monto,motivo=motivo,ncf=ncf,modalidad=modalidad,lineas=lineas)

@transaction.atomic
def avanzar_factoring(*,context,pk,estado,monto=0):
    _perm(context,"gestionar_factoring_o2c");cuenta_id=CesionFactoring.objects.values_list("cuenta_id",flat=True).get(pk=pk,empresa=context.empresa);cuenta=CuentaPorCobrar.objects.select_for_update().get(pk=cuenta_id,empresa=context.empresa);o=CesionFactoring.objects.select_for_update().get(pk=pk,empresa=context.empresa);permitidas={"SOLICITADA":"APROBADA","APROBADA":"CEDIDA","CEDIDA":"PAGADA"}
    if permitidas.get(o.estado)!=estado:raise ValidationError("Transición de factoring inválida.")
    anterior=o.estado;o.estado=estado;o.version_operativa+=1;o.save();HistorialFactoring.objects.create(cesion=o,estado_anterior=anterior,estado_nuevo=estado,usuario=context.usuario)
    if monto:MovimientoFactoring.objects.create(cesion=o,tipo=estado,monto=monto)
    if estado=="CEDIDA":
        cuenta.estado="CEDIDA_FACTORING";cuenta.save(update_fields=["estado","actualizado_en"])
        if cuenta.factura_id:
            factura=FacturaVenta.objects.select_for_update().get(pk=cuenta.factura_id,empresa=context.empresa);factura.estado="CEDIDA_FACTORING";factura.save(update_fields=["estado","actualizado_en"])
    evento={"APROBADA":CesionFactoringAprobada,"CEDIDA":CesionFactoringCedida,"PAGADA":CesionFactoringPagada}[estado];_audit(context,o,f"Factoring {estado.lower()}.");_emit(context,evento,o,estado.lower());return o
