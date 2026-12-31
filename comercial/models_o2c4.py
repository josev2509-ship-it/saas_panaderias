from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


def ruta_evidencia_fiscal_nota(instance, filename):
    extension = Path(filename or "").suffix.lower()
    return f"comercial/notas/anulaciones/{instance.empresa_id}/{uuid4().hex}{extension}"

class O2CBase(models.Model):
    empresa=models.ForeignKey("conduces.Empresa",on_delete=models.CASCADE);creado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name="+");creado_en=models.DateTimeField(auto_now_add=True);actualizado_en=models.DateTimeField(auto_now=True)
    class Meta:abstract=True
    def validar_tenant(self,*campos):
        e={}
        for f in campos:
            o=getattr(self,f,None)
            if o and getattr(o,"empresa_id",None)!=self.empresa_id:e[f]="El registro pertenece a otra empresa."
        if e:raise ValidationError(e)

class ReservaComercial(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("BORRADOR","PENDIENTE","PARCIAL","COMPLETA","LIBERADA","EXPIRADA","CANCELADA","CONSUMIDA")]
    numero=models.CharField(max_length=30);pedido=models.OneToOneField("comercial.Pedido",on_delete=models.PROTECT,related_name="reserva_comercial");estado=models.CharField(max_length=12,choices=ESTADOS,default="BORRADOR");expira_en=models.DateTimeField(null=True,blank=True);motivo=models.TextField(blank=True)
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_res_emp_num_uniq")];permissions=[("gestionar_reserva_comercial","Puede gestionar reservas comerciales")]
    def clean(self):self.validar_tenant("pedido")
class DetalleReservaComercial(models.Model):
    reserva=models.ForeignKey(ReservaComercial,on_delete=models.CASCADE,related_name="detalles");detalle_pedido=models.ForeignKey("comercial.DetallePedido",on_delete=models.PROTECT);producto=models.ForeignKey("inventario.ProductoInventario",on_delete=models.PROTECT);lote=models.ForeignKey("inventario.LoteInventario",on_delete=models.PROTECT,null=True,blank=True);cantidad_solicitada=models.DecimalField(max_digits=14,decimal_places=4);cantidad_reservada=models.DecimalField(max_digits=14,decimal_places=4,default=0);cantidad_consumida=models.DecimalField(max_digits=14,decimal_places=4,default=0)
    class Meta:constraints=[models.CheckConstraint(condition=Q(cantidad_solicitada__gt=0,cantidad_reservada__gte=0,cantidad_consumida__gte=0),name="o2c_detres_cant_pos")]
class HistorialReservaComercial(models.Model):
    reserva=models.ForeignKey(ReservaComercial,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=15);estado_nuevo=models.CharField(max_length=15);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);comentario=models.TextField(blank=True);fecha=models.DateTimeField(auto_now_add=True)

class PreparacionPedido(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("PENDIENTE","EN_PROCESO","PREPARADA","VALIDADA","CANCELADA")]
    numero=models.CharField(max_length=30);pedido=models.OneToOneField("comercial.Pedido",on_delete=models.PROTECT,related_name="preparacion_o2c");reserva=models.OneToOneField(ReservaComercial,on_delete=models.PROTECT);estado=models.CharField(max_length=15,choices=ESTADOS,default="PENDIENTE");operador=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name="preparaciones_o2c")
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_prep_emp_num_uniq")];permissions=[("gestionar_preparacion_o2c","Puede gestionar preparación O2C")]
class DetallePreparacionPedido(models.Model):
    preparacion=models.ForeignKey(PreparacionPedido,on_delete=models.CASCADE,related_name="detalles");detalle_reserva=models.OneToOneField(DetalleReservaComercial,on_delete=models.PROTECT);cantidad_preparada=models.DecimalField(max_digits=14,decimal_places=4,default=0);diferencia=models.DecimalField(max_digits=14,decimal_places=4,default=0)
class HistorialPreparacionPedido(models.Model):
    preparacion=models.ForeignKey(PreparacionPedido,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=15);estado_nuevo=models.CharField(max_length=15);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)
class TareaPicking(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("PENDIENTE","ASIGNADA","EN_PROCESO","COMPLETADA","VALIDADA","CANCELADA")]
    preparacion=models.OneToOneField(PreparacionPedido,on_delete=models.PROTECT,related_name="picking");estado=models.CharField(max_length=15,choices=ESTADOS,default="PENDIENTE");operador=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name="pickings_o2c")
    class Meta:permissions=[("gestionar_picking_o2c","Puede gestionar picking O2C")]
class DetallePicking(models.Model):
    picking=models.ForeignKey(TareaPicking,on_delete=models.CASCADE,related_name="detalles");detalle_preparacion=models.OneToOneField(DetallePreparacionPedido,on_delete=models.PROTECT);lote=models.ForeignKey("inventario.LoteInventario",on_delete=models.PROTECT,null=True,blank=True);cantidad=models.DecimalField(max_digits=14,decimal_places=4,default=0);diferencia=models.DecimalField(max_digits=14,decimal_places=4,default=0)
class PackingPedido(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("PENDIENTE","EN_PROCESO","EMPACADO","SELLADO","CANCELADO")]
    pedido=models.OneToOneField("comercial.Pedido",on_delete=models.PROTECT,related_name="packing_o2c");picking=models.OneToOneField(TareaPicking,on_delete=models.PROTECT);estado=models.CharField(max_length=15,choices=ESTADOS,default="PENDIENTE");bultos=models.PositiveIntegerField(default=0);peso_total=models.DecimalField(max_digits=14,decimal_places=4,default=0)
    class Meta:permissions=[("gestionar_packing_o2c","Puede gestionar packing O2C")]
class PaquetePedido(models.Model):
    packing=models.ForeignKey(PackingPedido,on_delete=models.CASCADE,related_name="paquetes");codigo=models.CharField(max_length=50);peso=models.DecimalField(max_digits=14,decimal_places=4,default=0);volumen=models.DecimalField(max_digits=14,decimal_places=4,default=0);sellado=models.BooleanField(default=False)
    class Meta:constraints=[models.UniqueConstraint(fields=["packing","codigo"],name="o2c_paquete_codigo_uniq")]
class DetallePaquetePedido(models.Model):
    paquete=models.ForeignKey(PaquetePedido,on_delete=models.CASCADE,related_name="detalles");detalle_picking=models.ForeignKey(DetallePicking,on_delete=models.PROTECT);cantidad=models.DecimalField(max_digits=14,decimal_places=4)

class DespachoComercial(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("BORRADOR","PREPARANDO","LISTO","DESPACHADO","EN_RUTA","PARCIALMENTE_ENTREGADO","COMPLETADO","CANCELADO")]
    numero=models.CharField(max_length=30);fecha=models.DateField();estado=models.CharField(max_length=25,choices=ESTADOS,default="BORRADOR");ruta=models.ForeignKey("comercial.RutaComercial",on_delete=models.PROTECT,null=True,blank=True);chofer=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name="despachos_o2c");vehiculo=models.CharField(max_length=80,blank=True);pedidos=models.ManyToManyField("comercial.Pedido",through="DetalleDespachoComercial")
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_des_emp_num_uniq")];permissions=[("gestionar_despacho_o2c","Puede gestionar despachos O2C"),("autorizar_salida_o2c","Puede autorizar salida O2C")]
class DetalleDespachoComercial(models.Model):
    despacho=models.ForeignKey(DespachoComercial,on_delete=models.CASCADE,related_name="detalles");pedido=models.OneToOneField("comercial.Pedido",on_delete=models.PROTECT);packing=models.OneToOneField(PackingPedido,on_delete=models.PROTECT)
class HistorialDespachoComercial(models.Model):
    despacho=models.ForeignKey(DespachoComercial,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=25);estado_nuevo=models.CharField(max_length=25);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)
class ChecklistDespacho(models.Model):
    despacho=models.ForeignKey(DespachoComercial,on_delete=models.CASCADE,related_name="checklist");item=models.CharField(max_length=150);completado=models.BooleanField(default=False);verificado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True)

class ConduceComercial(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("BORRADOR","EMITIDO","EN_RUTA","ENTREGADO_PARCIAL","ENTREGADO","RECHAZADO","DEVUELTO","ANULADO")]
    numero=models.CharField(max_length=30);despacho=models.OneToOneField(DespachoComercial,on_delete=models.PROTECT,related_name="conduce");estado=models.CharField(max_length=20,choices=ESTADOS,default="BORRADOR");legacy_id=models.PositiveBigIntegerField(null=True,blank=True);emitido_en=models.DateTimeField(null=True,blank=True);qr_token=models.CharField(max_length=64,blank=True)
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_cond_emp_num_uniq")];permissions=[("emitir_conduce_o2c","Puede emitir conduces O2C"),("anular_conduce_o2c","Puede anular conduces O2C")]
class DetalleConduceComercial(models.Model):
    conduce=models.ForeignKey(ConduceComercial,on_delete=models.CASCADE,related_name="detalles");detalle_pedido=models.ForeignKey("comercial.DetallePedido",on_delete=models.PROTECT);descripcion=models.CharField(max_length=255);cantidad=models.DecimalField(max_digits=14,decimal_places=4);unidad=models.CharField(max_length=30)
class HistorialConduceComercial(models.Model):
    conduce=models.ForeignKey(ConduceComercial,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=20);estado_nuevo=models.CharField(max_length=20);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)

class EntregaComercial(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("PENDIENTE","EN_RUTA","EN_SITIO","ENTREGADA_PARCIAL","ENTREGADA","RECHAZADA","DEVUELTA","CANCELADA")]
    numero=models.CharField(max_length=30);conduce=models.OneToOneField(ConduceComercial,on_delete=models.PROTECT,related_name="entrega");estado=models.CharField(max_length=20,choices=ESTADOS,default="PENDIENTE");receptor=models.CharField(max_length=180,blank=True);documento_receptor=models.CharField(max_length=50,blank=True);latitud=models.DecimalField(max_digits=10,decimal_places=7,null=True,blank=True);longitud=models.DecimalField(max_digits=10,decimal_places=7,null=True,blank=True);confirmada_en=models.DateTimeField(null=True,blank=True)
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_ent_emp_num_uniq")];permissions=[("gestionar_entrega_o2c","Puede gestionar entregas O2C"),("reabrir_entrega_o2c","Puede reabrir entregas O2C")]
class DetalleEntregaComercial(models.Model):
    entrega=models.ForeignKey(EntregaComercial,on_delete=models.CASCADE,related_name="detalles");detalle_conduce=models.OneToOneField(DetalleConduceComercial,on_delete=models.PROTECT);cantidad_entregada=models.DecimalField(max_digits=14,decimal_places=4,default=0);cantidad_rechazada=models.DecimalField(max_digits=14,decimal_places=4,default=0)
class EvidenciaEntrega(models.Model):
    entrega=models.ForeignKey(EntregaComercial,on_delete=models.CASCADE,related_name="evidencias");tipo=models.CharField(max_length=20,choices=[("FIRMA","Firma"),("FOTO","Foto"),("DOCUMENTO","Documento")]);archivo=models.FileField(upload_to="comercial/entregas/");hash_archivo=models.CharField(max_length=64);creado_en=models.DateTimeField(auto_now_add=True)
class IncidenciaEntrega(models.Model):
    entrega=models.ForeignKey(EntregaComercial,on_delete=models.CASCADE,related_name="incidencias");tipo=models.CharField(max_length=30);descripcion=models.TextField();resuelta=models.BooleanField(default=False);creado_en=models.DateTimeField(auto_now_add=True)
class HistorialEntregaComercial(models.Model):
    entrega=models.ForeignKey(EntregaComercial,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=20);estado_nuevo=models.CharField(max_length=20);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)

class FacturaVenta(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("BORRADOR","EMITIDA","PARCIALMENTE_COBRADA","COBRADA","VENCIDA","CEDIDA_FACTORING","ANULADA","NOTA_CREDITO_PARCIAL","NOTA_CREDITO_TOTAL")]
    numero=models.CharField(max_length=30);cliente=models.ForeignKey("comercial.Cliente",on_delete=models.PROTECT,related_name="facturas_venta");pedido=models.ForeignKey("comercial.Pedido",on_delete=models.PROTECT,null=True,blank=True,related_name="facturas_venta");entrega=models.ForeignKey(EntregaComercial,on_delete=models.PROTECT,null=True,blank=True,related_name="facturas");moneda=models.ForeignKey("catalogos.MonedaEmpresa",on_delete=models.PROTECT);tasa_cambio=models.DecimalField(max_digits=18,decimal_places=6,default=1);dimensiones=models.JSONField(default=dict,blank=True);fecha=models.DateField();vence_el=models.DateField();ncf=models.CharField(max_length=30,blank=True);estado=models.CharField(max_length=25,choices=ESTADOS,default="BORRADOR");subtotal=models.DecimalField(max_digits=18,decimal_places=2,default=0);descuento=models.DecimalField(max_digits=18,decimal_places=2,default=0);impuesto=models.DecimalField(max_digits=18,decimal_places=2,default=0);total=models.DecimalField(max_digits=18,decimal_places=2,default=0);legacy_id=models.PositiveBigIntegerField(null=True,blank=True)
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_fac_emp_num_uniq"),models.UniqueConstraint(fields=["empresa","ncf"],condition=~Q(ncf=""),name="o2c_fac_emp_ncf_uniq")];permissions=[("emitir_factura_venta","Puede emitir facturas de venta"),("anular_factura_venta","Puede anular facturas de venta")]
class DetalleFacturaVenta(models.Model):
    factura=models.ForeignKey(FacturaVenta,on_delete=models.CASCADE,related_name="detalles");detalle_pedido=models.ForeignKey("comercial.DetallePedido",on_delete=models.PROTECT,null=True,blank=True);descripcion=models.CharField(max_length=255);cantidad=models.DecimalField(max_digits=14,decimal_places=4);precio=models.DecimalField(max_digits=18,decimal_places=4);descuento=models.DecimalField(max_digits=18,decimal_places=2,default=0);impuesto=models.DecimalField(max_digits=18,decimal_places=2,default=0);total=models.DecimalField(max_digits=18,decimal_places=2);snapshot=models.JSONField(default=dict)
class HistorialFacturaVenta(models.Model):
    factura=models.ForeignKey(FacturaVenta,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=25);estado_nuevo=models.CharField(max_length=25);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)
class VersionFacturaVenta(models.Model):
    factura=models.ForeignKey(FacturaVenta,on_delete=models.CASCADE,related_name="versiones");version=models.PositiveIntegerField();snapshot=models.JSONField();hash_contenido=models.CharField(max_length=64);fecha=models.DateTimeField(auto_now_add=True)
    class Meta:constraints=[models.UniqueConstraint(fields=["factura","version"],name="o2c_verfac_uniq")]

class NotaVentaBase(O2CBase):
    MODALIDADES=[("COMERCIAL","Comercial"),("GUBERNAMENTAL","Gubernamental")]
    numero=models.CharField(max_length=30);factura=models.ForeignKey(FacturaVenta,on_delete=models.PROTECT);moneda=models.ForeignKey("catalogos.MonedaEmpresa",on_delete=models.PROTECT,null=True,blank=True);tasa_cambio=models.DecimalField(max_digits=18,decimal_places=6,default=1);dimensiones=models.JSONField(default=dict,blank=True);fecha=models.DateField(default=timezone.localdate);modalidad=models.CharField(max_length=20,choices=MODALIDADES,default="COMERCIAL");motivo=models.TextField();comprobante=models.OneToOneField("conduces.ComprobanteFiscal",on_delete=models.PROTECT,null=True,blank=True,related_name="+");ncf=models.CharField(max_length=30,blank=True);ncf_modificado=models.CharField(max_length=30,blank=True);clave_idempotencia=models.CharField(max_length=64,blank=True);estado=models.CharField(max_length=15,choices=[("BORRADOR","Borrador"),("APROBADA","Aprobada"),("EMITIDA","Emitida"),("ANULADA","Anulada")],default="BORRADOR");subtotal_exento=models.DecimalField(max_digits=18,decimal_places=2,default=0);subtotal_gravado=models.DecimalField(max_digits=18,decimal_places=2,default=0);impuesto=models.DecimalField(max_digits=18,decimal_places=2,default=0);total=models.DecimalField(max_digits=18,decimal_places=2,default=0);pdf_original=models.FileField(upload_to="comercial/notas/",blank=True);pdf_hash=models.CharField(max_length=64,blank=True);pdf_generado_en=models.DateTimeField(null=True,blank=True);pdf_plantilla_version=models.CharField(max_length=30,blank=True)
    class Meta:abstract=True
    def save(self,*args,**kwargs):
        if self.pk:
            anterior=self.__class__.objects.filter(pk=self.pk).values("pdf_original","pdf_hash","pdf_generado_en","pdf_plantilla_version").first()
            if anterior and anterior["pdf_original"]:
                actual=(self.pdf_original.name,self.pdf_hash,self.pdf_generado_en,self.pdf_plantilla_version)
                previo=(anterior["pdf_original"],anterior["pdf_hash"],anterior["pdf_generado_en"],anterior["pdf_plantilla_version"])
                if actual!=previo:raise ValidationError("El PDF original emitido es inmutable.")
        return super().save(*args,**kwargs)
    def delete(self,*args,**kwargs):
        if self.estado!="BORRADOR" or self.ncf:
            raise ValidationError("Las notas emitidas no se eliminan físicamente.")
        return super().delete(*args,**kwargs)
class NotaCreditoVenta(NotaVentaBase):
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_nc_emp_num_uniq"),models.UniqueConstraint(fields=["empresa","ncf"],condition=~Q(ncf=""),name="o2c_nc_emp_ncf_uniq"),models.UniqueConstraint(fields=["empresa","clave_idempotencia"],condition=~Q(clave_idempotencia=""),name="o2c_nc_emp_idem_uniq")]
class DetalleNotaCreditoVenta(models.Model):
    nota=models.ForeignKey(NotaCreditoVenta,on_delete=models.CASCADE,related_name="detalles");detalle_factura=models.ForeignKey(DetalleFacturaVenta,on_delete=models.PROTECT,null=True,blank=True);descripcion=models.CharField(max_length=255);cantidad=models.DecimalField(max_digits=14,decimal_places=4);precio_unitario=models.DecimalField(max_digits=18,decimal_places=4,default=0);subtotal_exento=models.DecimalField(max_digits=18,decimal_places=2,default=0);subtotal_gravado=models.DecimalField(max_digits=18,decimal_places=2,default=0);impuesto=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto=models.DecimalField(max_digits=18,decimal_places=2)
class NotaDebitoVenta(NotaVentaBase):
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_nd_emp_num_uniq"),models.UniqueConstraint(fields=["empresa","ncf"],condition=~Q(ncf=""),name="o2c_nd_emp_ncf_uniq"),models.UniqueConstraint(fields=["empresa","clave_idempotencia"],condition=~Q(clave_idempotencia=""),name="o2c_nd_emp_idem_uniq")]
class DetalleNotaDebitoVenta(models.Model):
    nota=models.ForeignKey(NotaDebitoVenta,on_delete=models.CASCADE,related_name="detalles");detalle_factura=models.ForeignKey(DetalleFacturaVenta,on_delete=models.PROTECT,null=True,blank=True);descripcion=models.CharField(max_length=255);cantidad=models.DecimalField(max_digits=14,decimal_places=4);precio_unitario=models.DecimalField(max_digits=18,decimal_places=4,default=0);subtotal_exento=models.DecimalField(max_digits=18,decimal_places=2,default=0);subtotal_gravado=models.DecimalField(max_digits=18,decimal_places=2,default=0);impuesto=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto=models.DecimalField(max_digits=18,decimal_places=2)

class SolicitudAnulacionNotaVenta(O2CBase):
    TIPOS=[("CREDITO","Crédito"),("DEBITO","Débito")]
    ESTADOS=[("SOLICITADA","Solicitada"),("AUTORIZADA","Autorizada"),("RECHAZADA","Rechazada"),("EJECUTADA","Ejecutada")]
    ESTADOS_FISCALES=[("NO_APLICA","No aplica"),("PENDIENTE_GESTION_FISCAL","Pendiente de gestión fiscal"),("GESTION_FISCAL_CONFIRMADA","Gestión fiscal confirmada")]
    tipo_nota=models.CharField(max_length=10,choices=TIPOS)
    nota_credito=models.ForeignKey(NotaCreditoVenta,on_delete=models.PROTECT,null=True,blank=True,related_name="solicitudes_anulacion")
    nota_debito=models.ForeignKey(NotaDebitoVenta,on_delete=models.PROTECT,null=True,blank=True,related_name="solicitudes_anulacion")
    estado=models.CharField(max_length=12,choices=ESTADOS,default="SOLICITADA")
    estado_fiscal=models.CharField(max_length=30,choices=ESTADOS_FISCALES,default="NO_APLICA")
    motivo=models.TextField()
    motivo_rechazo=models.TextField(blank=True)
    clave_idempotencia=models.CharField(max_length=64)
    solicitado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="solicitudes_anulacion_notas")
    solicitado_en=models.DateTimeField(auto_now_add=True)
    autorizado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="autorizaciones_anulacion_notas")
    autorizado_en=models.DateTimeField(null=True,blank=True)
    ejecutado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="ejecuciones_anulacion_notas")
    ejecutado_en=models.DateTimeField(null=True,blank=True)
    asiento_reversion_id=models.PositiveBigIntegerField(null=True,blank=True)
    gestion_fiscal_confirmada_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="confirmaciones_fiscales_anulacion_notas")
    gestion_fiscal_confirmada_en=models.DateTimeField(null=True,blank=True)
    gestion_fiscal_confirmacion_origen=models.CharField(max_length=20,blank=True,choices=[("MANUAL","Confirmación manual"),("EXTERNA","Respuesta externa auténtica")])
    class Meta:
        constraints=[
            models.CheckConstraint(condition=(Q(tipo_nota="CREDITO",nota_credito__isnull=False,nota_debito__isnull=True)|Q(tipo_nota="DEBITO",nota_credito__isnull=True,nota_debito__isnull=False)),name="o2c_solanu_nota_tipo_ck"),
            models.UniqueConstraint(fields=["empresa","clave_idempotencia"],name="o2c_solanu_emp_idem_uniq"),
        ]
        permissions=[
            ("solicitar_anulacion_nota","Puede solicitar la anulación de notas de venta"),
            ("autorizar_anulacion_nota","Puede autorizar la anulación de notas de venta"),
            ("ejecutar_anulacion_nota","Puede ejecutar la anulación de notas de venta"),
            ("documentar_gestion_fiscal_nota","Puede documentar la gestión fiscal de notas"),
            ("confirmar_gestion_fiscal_nota","Puede confirmar la gestión fiscal de notas"),
            ("ver_evidencia_fiscal_nota","Puede consultar evidencias fiscales de notas"),
        ]
    @property
    def nota(self):return self.nota_credito if self.tipo_nota=="CREDITO" else self.nota_debito


class EvidenciaFiscalAnulacionNota(O2CBase):
    solicitud=models.ForeignKey(SolicitudAnulacionNotaVenta,on_delete=models.PROTECT,related_name="evidencias_fiscales")
    referencia=models.CharField(max_length=120)
    resultado=models.TextField()
    procedencia=models.CharField(max_length=120)
    fecha_gestion=models.DateTimeField()
    archivo=models.FileField(upload_to=ruta_evidencia_fiscal_nota,blank=True)
    nombre_original=models.CharField(max_length=255,blank=True)
    tipo_contenido=models.CharField(max_length=100,blank=True)
    tamano=models.PositiveBigIntegerField(default=0)
    hash_archivo=models.CharField(max_length=64,blank=True)
    clave_idempotencia=models.CharField(max_length=64)
    registrado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="evidencias_fiscales_anulacion_notas")
    class Meta:
        ordering=["-creado_en","-pk"]
        constraints=[models.UniqueConstraint(fields=["empresa","clave_idempotencia"],name="o2c_evifiscal_emp_idem_uniq")]
    def clean(self):self.validar_tenant("solicitud")
    def delete(self,*args,**kwargs):raise ValidationError("La evidencia fiscal no se elimina físicamente.")

class CuentaPorCobrar(O2CBase):
    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("PENDIENTE","PARCIAL","COBRADA","VENCIDA","EN_MORA","CEDIDA_FACTORING","EN_DISPUTA","CANCELADA")]
    factura=models.OneToOneField(FacturaVenta,on_delete=models.PROTECT,related_name="cuenta_cobrar",null=True,blank=True);factura_historica=models.OneToOneField("conduces.Factura",on_delete=models.PROTECT,related_name="cuenta_cobrar",null=True,blank=True);cliente=models.ForeignKey("comercial.Cliente",on_delete=models.PROTECT,related_name="cuentas_cobrar",null=True,blank=True);cliente_nombre=models.CharField(max_length=255,blank=True);cliente_rnc=models.CharField(max_length=30,blank=True);moneda=models.ForeignKey("catalogos.MonedaEmpresa",on_delete=models.PROTECT,null=True,blank=True);fecha_emision=models.DateField();fecha_vencimiento=models.DateField(null=True,blank=True);monto_original=models.DecimalField(max_digits=18,decimal_places=2);saldo=models.DecimalField(max_digits=18,decimal_places=2);estado=models.CharField(max_length=20,choices=ESTADOS,default="PENDIENTE");bucket_aging=models.CharField(max_length=12,default="CORRIENTE");requiere_revision=models.BooleanField(default=False);observacion_revision=models.TextField(blank=True)
    class Meta:
        permissions=[("gestionar_cxc","Puede gestionar cuentas por cobrar"),("exportar_cxc","Puede exportar CxC")]
        constraints=[models.CheckConstraint(condition=(Q(factura__isnull=False,factura_historica__isnull=True)|Q(factura__isnull=True,factura_historica__isnull=False)),name="o2c_cxc_un_origen_ck")]
    @property
    def origen(self):return "O2C" if self.factura_id else "TRADICIONAL"
    @property
    def documento(self):return self.factura or self.factura_historica
    @property
    def numero_documento(self):return self.factura.numero if self.factura_id else (self.factura_historica.comprobante.ncf if self.factura_historica.comprobante_id else f"HIST-{self.factura_historica_id}")
    @property
    def ncf_documento(self):return self.factura.ncf if self.factura_id else (self.factura_historica.comprobante.ncf if self.factura_historica.comprobante_id else "")
class MovimientoCxC(models.Model):
    cuenta=models.ForeignKey(CuentaPorCobrar,on_delete=models.CASCADE,related_name="movimientos");tipo=models.CharField(max_length=20,choices=[("CARGO","Cargo"),("COBRO","Cobro"),("NOTA_CREDITO","Nota crédito"),("NOTA_DEBITO","Nota débito"),("REVERSO","Reverso")]);monto=models.DecimalField(max_digits=18,decimal_places=2);saldo_anterior=models.DecimalField(max_digits=18,decimal_places=2);saldo_posterior=models.DecimalField(max_digits=18,decimal_places=2);referencia=models.CharField(max_length=80);fecha=models.DateTimeField(auto_now_add=True)
class CuotaCxC(models.Model):
    cuenta=models.ForeignKey(CuentaPorCobrar,on_delete=models.CASCADE,related_name="cuotas");numero=models.PositiveIntegerField();vence_el=models.DateField();monto=models.DecimalField(max_digits=18,decimal_places=2);saldo=models.DecimalField(max_digits=18,decimal_places=2)
class PromesaPago(models.Model):
    cuenta=models.ForeignKey(CuentaPorCobrar,on_delete=models.CASCADE,related_name="promesas");fecha_prometida=models.DateField();monto=models.DecimalField(max_digits=18,decimal_places=2);estado=models.CharField(max_length=12,choices=[("PENDIENTE","Pendiente"),("CUMPLIDA","Cumplida"),("INCUMPLIDA","Incumplida")],default="PENDIENTE");observaciones=models.TextField(blank=True)
class HistorialCxC(models.Model):
    cuenta=models.ForeignKey(CuentaPorCobrar,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=20);estado_nuevo=models.CharField(max_length=20);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)

class ReciboCobro(O2CBase):
    METODOS=[(x,x.title()) for x in ("EFECTIVO","TRANSFERENCIA","CHEQUE","TARJETA","DEPOSITO","RETENCION","COMPENSACION","FACTORING","OTRO")];ESTADOS=[(x,x.replace("_"," ").title()) for x in ("BORRADOR","REGISTRADO","PARCIALMENTE_APLICADO","APLICADO","ANULADO","REVERTIDO")]
    numero=models.CharField(max_length=30);cliente=models.ForeignKey("comercial.Cliente",on_delete=models.PROTECT,related_name="recibos_cobro");moneda=models.ForeignKey("catalogos.MonedaEmpresa",on_delete=models.PROTECT);tasa_cambio=models.DecimalField(max_digits=18,decimal_places=6,default=1);dimensiones=models.JSONField(default=dict,blank=True);fecha=models.DateField();metodo=models.CharField(max_length=20,choices=METODOS);monto=models.DecimalField(max_digits=18,decimal_places=2);monto_aplicado=models.DecimalField(max_digits=18,decimal_places=2,default=0);referencia=models.CharField(max_length=100,blank=True);estado=models.CharField(max_length=25,choices=ESTADOS,default="BORRADOR")
    class Meta:constraints=[models.UniqueConstraint(fields=["empresa","numero"],name="o2c_rec_emp_num_uniq")];permissions=[("registrar_cobro","Puede registrar cobros"),("revertir_cobro","Puede revertir cobros")]
class AplicacionCobro(models.Model):
    recibo=models.ForeignKey(ReciboCobro,on_delete=models.PROTECT,related_name="aplicaciones");cuenta=models.ForeignKey(CuentaPorCobrar,on_delete=models.PROTECT,related_name="aplicaciones");monto=models.DecimalField(max_digits=18,decimal_places=2);monto_moneda_cobro=models.DecimalField(max_digits=18,decimal_places=2,default=0);tasa_factura=models.DecimalField(max_digits=18,decimal_places=6,default=1);tasa_cobro=models.DecimalField(max_digits=18,decimal_places=6,default=1);diferencia_cambiaria=models.DecimalField(max_digits=18,decimal_places=2,default=0);revertida=models.BooleanField(default=False);fecha=models.DateTimeField(auto_now_add=True)
    class Meta:constraints=[models.CheckConstraint(condition=Q(monto__gt=0),name="o2c_aplic_monto_pos")]
class HistorialCobro(models.Model):
    recibo=models.ForeignKey(ReciboCobro,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=25);estado_nuevo=models.CharField(max_length=25);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)

class EntidadFactoring(O2CBase):
    """Rol financiero explícito. No crea obligaciones de proveedor."""
    nombre = models.CharField(max_length=180)
    identificacion = models.CharField(max_length=30, blank=True)
    contacto = models.CharField(max_length=180, blank=True)
    activa = models.BooleanField(default=True)
    proveedor = models.ForeignKey(
        "compras.Proveedor", null=True, blank=True, on_delete=models.PROTECT,
        related_name="roles_factoring",
    )

    class Meta:
        ordering = ("nombre", "pk")
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("empresa", "nombre"), name="factor_nombre_empresa_uniq"),
            models.UniqueConstraint(fields=("empresa", "proveedor"), name="factor_proveedor_empresa_uniq"),
        ]

    def clean(self):
        self.validar_tenant("proveedor")

    def __str__(self):
        return self.nombre


class CesionFactoring(O2CBase):
    entidad_factor = models.ForeignKey(
        EntidadFactoring, null=True, blank=True, on_delete=models.PROTECT, related_name="cesiones",
    )

    def clean(self):
        self.validar_tenant("cuenta", "entidad_factor")

    ESTADOS=[(x,x.replace("_"," ").title()) for x in ("BORRADOR","SOLICITADA","APROBADA","CEDIDA","DESEMBOLSADA","PAGADA","PAGADA_ESTADO","LIQUIDADA","RECHAZADA","CANCELADA")]
    numero=models.CharField(max_length=30);cuenta=models.OneToOneField(CuentaPorCobrar,on_delete=models.PROTECT,related_name="cesion_factoring");factor=models.CharField(max_length=180);porcentaje_anticipo=models.DecimalField(max_digits=5,decimal_places=2);monto_cedido=models.DecimalField(max_digits=18,decimal_places=2);estado=models.CharField(max_length=15,choices=ESTADOS,default="BORRADOR")
    identificacion_factor=models.CharField(max_length=30,blank=True);contacto_factor=models.CharField(max_length=180,blank=True);referencia_contrato=models.CharField(max_length=100,blank=True)
    modalidad_anticipo=models.CharField(max_length=15,choices=[("PORCENTAJE","Porcentaje"),("MONTO_FIJO","Monto fijo")],default="PORCENTAJE");base_anticipo=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto_anticipo_acordado=models.DecimalField(max_digits=18,decimal_places=2,default=0)
    comision=models.DecimalField(max_digits=18,decimal_places=2,default=0);base_comision=models.DecimalField(max_digits=18,decimal_places=2,default=0);costo_financiero=models.DecimalField(max_digits=18,decimal_places=2,default=0);descuentos_adicionales=models.DecimalField(max_digits=18,decimal_places=2,default=0);retencion=models.DecimalField(max_digits=18,decimal_places=2,default=0);neto_recibido=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto_pagado_estado=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto_liberado=models.DecimalField(max_digits=18,decimal_places=2,default=0);saldo_pendiente=models.DecimalField(max_digits=18,decimal_places=2,default=0);moneda=models.ForeignKey("catalogos.MonedaEmpresa",on_delete=models.PROTECT,null=True,blank=True);tasa_cambio=models.DecimalField(max_digits=18,decimal_places=6,default=1);dimensiones=models.JSONField(default=dict,blank=True);vence_el=models.DateField(null=True,blank=True);desembolsado_en=models.DateTimeField(null=True,blank=True);liquidado_en=models.DateTimeField(null=True,blank=True);referencia_desembolso=models.CharField(max_length=100,blank=True);version_operativa=models.PositiveIntegerField(default=1)
    class Meta:
        permissions=[
            ("gestionar_factoring_o2c","Puede gestionar factoring O2C"),
            ("cerrar_factoring_o2c","Puede confirmar el cierre de factoring"),
            ("reabrir_factoring_o2c","Puede reabrir un cierre de factoring"),
            ("revertir_movimiento_factoring","Puede revertir movimientos de factoring"),
        ]
class MovimientoFactoring(models.Model):
    cesion=models.ForeignKey(CesionFactoring,on_delete=models.CASCADE,related_name="movimientos");tipo=models.CharField(max_length=25);monto=models.DecimalField(max_digits=18,decimal_places=2);fecha_efectiva=models.DateField(null=True,blank=True);referencia=models.CharField(max_length=100,blank=True);observaciones=models.TextField(blank=True);clave_idempotencia=models.CharField(max_length=64,blank=True);hash_solicitud=models.CharField(max_length=64,blank=True);creado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True);fecha=models.DateTimeField(auto_now_add=True)
    fecha_tecnica_0017 = models.DateField(null=True, blank=True, editable=False)
    moneda=models.ForeignKey("catalogos.MonedaEmpresa",on_delete=models.PROTECT,null=True,blank=True);medio=models.CharField(max_length=30,blank=True);monto_anticipo=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto_remanente=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto_reserva=models.DecimalField(max_digits=18,decimal_places=2,default=0);monto_no_aplicado=models.DecimalField(max_digits=18,decimal_places=2,default=0);aplicado_cxc=models.DecimalField(max_digits=18,decimal_places=2,default=0);recibo_cobro=models.OneToOneField(ReciboCobro,on_delete=models.PROTECT,null=True,blank=True,related_name="movimiento_factoring_estado");reverso_de=models.OneToOneField("self",on_delete=models.PROTECT,null=True,blank=True,related_name="reversion");motivo_reversion=models.TextField(blank=True)
    class Meta:
        constraints=[
            models.UniqueConstraint(fields=["cesion","clave_idempotencia"],condition=~Q(clave_idempotencia=""),name="o2c_movfact_cesion_idem_uniq"),
            models.CheckConstraint(condition=Q(monto__gt=0),name="o2c_movfact_monto_pos_ck"),
            models.CheckConstraint(condition=Q(monto_anticipo__gte=0,monto_remanente__gte=0,monto_reserva__gte=0,monto_no_aplicado__gte=0,aplicado_cxc__gte=0),name="o2c_movfact_desglose_no_neg_ck"),
            models.CheckConstraint(condition=Q(monto__gte=models.F("monto_anticipo")+models.F("monto_remanente")+models.F("monto_reserva")+models.F("monto_no_aplicado")),name="o2c_movfact_desglose_lte_ck"),
        ]

class ConfirmacionLiquidacionFactoring(models.Model):
    MODALIDADES=[("MONTO_FIJO","Monto fijo"),("PORCENTAJE","Porcentaje")]
    cesion=models.ForeignKey(CesionFactoring,on_delete=models.PROTECT,related_name="confirmaciones_liquidacion");version=models.PositiveIntegerField();vigente=models.BooleanField(default=True);modalidad_comision=models.CharField(max_length=15,choices=MODALIDADES);base_comision=models.DecimalField(max_digits=18,decimal_places=2);tasa_comision=models.DecimalField(max_digits=9,decimal_places=4,default=0);comision_final=models.DecimalField(max_digits=18,decimal_places=2);otras_deducciones_finales=models.DecimalField(max_digits=18,decimal_places=2,default=0);ajuste_comision_aplicada=models.DecimalField(max_digits=18,decimal_places=2,default=0);ajuste_otras_deducciones=models.DecimalField(max_digits=18,decimal_places=2,default=0);referencia=models.CharField(max_length=120);fecha_efectiva=models.DateField();clave_idempotencia=models.CharField(max_length=64);hash_solicitud=models.CharField(max_length=64);confirmado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="confirmaciones_liquidacion_factoring");confirmado_en=models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering=["-version"]
        constraints=[
            models.UniqueConstraint(fields=["cesion","version"],name="o2c_conffact_cesion_version_uniq"),
            models.UniqueConstraint(fields=["cesion","clave_idempotencia"],name="o2c_conffact_cesion_idem_uniq"),
            models.UniqueConstraint(fields=["cesion"],condition=Q(vigente=True),name="o2c_conffact_cesion_vigente_uniq"),
            models.CheckConstraint(condition=Q(base_comision__gt=0,comision_final__gte=0,otras_deducciones_finales__gte=0),name="o2c_conffact_importes_ck"),
        ]

class CierreFactoring(models.Model):
    ESTADOS=[("VIGENTE","Vigente"),("REABIERTO","Reabierto")]
    cesion=models.ForeignKey(CesionFactoring,on_delete=models.PROTECT,related_name="cierres");ciclo=models.PositiveIntegerField();estado=models.CharField(max_length=12,choices=ESTADOS,default="VIGENTE");estado_anterior=models.CharField(max_length=15);version_operativa=models.PositiveIntegerField();confirmacion=models.ForeignKey(ConfirmacionLiquidacionFactoring,on_delete=models.PROTECT,null=True,blank=True,related_name="cierres");cierre_anterior=models.ForeignKey("self",on_delete=models.PROTECT,null=True,blank=True,related_name="cierres_posteriores");historico_sin_respaldo=models.BooleanField(default=False)
    monto_cedido=models.DecimalField(max_digits=18,decimal_places=2);comision_final=models.DecimalField(max_digits=18,decimal_places=2);otras_deducciones=models.DecimalField(max_digits=18,decimal_places=2);neto_definitivo=models.DecimalField(max_digits=18,decimal_places=2);depositos_efectivos=models.DecimalField(max_digits=18,decimal_places=2);diferencia_firmada=models.DecimalField(max_digits=18,decimal_places=2);reserva_retenida=models.DecimalField(max_digits=18,decimal_places=2);reserva_liberada=models.DecimalField(max_digits=18,decimal_places=2);reserva_recibida=models.DecimalField(max_digits=18,decimal_places=2);pago_deudor_aplicado=models.DecimalField(max_digits=18,decimal_places=2);ultimo_deposito_en=models.DateField(null=True,blank=True)
    clave_idempotencia=models.CharField(max_length=64);hash_solicitud=models.CharField(max_length=64);cerrado_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="cierres_factoring");cerrado_en=models.DateTimeField(null=True,blank=True);clave_reapertura=models.CharField(max_length=64,blank=True);hash_reapertura=models.CharField(max_length=64,blank=True);motivo_reapertura=models.TextField(blank=True);reabierto_por=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="reaperturas_factoring");reabierto_en=models.DateTimeField(null=True,blank=True)
    class Meta:
        ordering=["-ciclo"]
        constraints=[
            models.UniqueConstraint(fields=["cesion","ciclo"],name="o2c_cierrefact_cesion_ciclo_uniq"),
            models.UniqueConstraint(fields=["cesion","clave_idempotencia"],name="o2c_cierrefact_cesion_idem_uniq"),
            models.UniqueConstraint(fields=["cesion"],condition=Q(estado="VIGENTE"),name="o2c_cierrefact_cesion_vigente_uniq"),
        ]
class HistorialFactoring(models.Model):
    cesion=models.ForeignKey(CesionFactoring,on_delete=models.CASCADE,related_name="historial");estado_anterior=models.CharField(max_length=15);estado_nuevo=models.CharField(max_length=15);usuario=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True);fecha=models.DateTimeField(auto_now_add=True)
