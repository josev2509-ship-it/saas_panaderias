from django import forms
from django.core.exceptions import ValidationError

from catalogos.models import Almacen, CentroCosto, CondicionPago, Impuesto, MonedaEmpresa, TipoCompra, UnidadMedida
from core.contact_identity import (
    TIPOS_IDENTIFICACION, inferir_tipo_identificacion,
    normalizar_identificacion, validar_identificacion,
)
from inventario.models import ProductoInventario
from .models import (
    CategoriaProveedor, ContactoProveedor, CuentaBancariaProveedor,
    DireccionProveedor, ProductoProveedor, Proveedor, ProveedorLegadoMap,
    DetalleSolicitudCompra, DetalleRFQ, SolicitudCompra,
    ExpedienteCompra,ProcesoRFQ,CriterioEvaluacionRFQ,ReglaParticipacionRFQ,InvitacionProveedorRFQ,SolicitudExpedienteCompra,
)


class ScopedForm(forms.ModelForm):
    def __init__(self,*args,empresa=None,**kwargs):
        self.empresa=empresa
        super().__init__(*args,**kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class","form-control")
        scoped={
            "categoria":CategoriaProveedor,"proveedor":Proveedor,"proveedor_nuevo":Proveedor,
            "producto":ProductoInventario,"moneda":MonedaEmpresa,"moneda_habitual":MonedaEmpresa,
            "condicion_pago":CondicionPago,"impuesto_predeterminado":Impuesto,
            "unidad_compra":UnidadMedida,"unidad_base_producto":UnidadMedida,
        }
        for name,model in scoped.items():
            if name in self.fields and empresa:
                self.fields[name].queryset=model.objects.filter(empresa=empresa)


class ProveedorForm(ScopedForm):
    tipo_identificacion=forms.ChoiceField(
        label="Tipo de identificación",choices=TIPOS_IDENTIFICACION,required=False,
    )
    BASIC_FIELDS=(
        "codigo","tipo_persona","razon_social","nombre_comercial",
        "tipo_identificacion","rnc_identificacion","correo","telefono",
    )

    class Meta:
        model=Proveedor
        exclude=("empresa","estado","bloqueado","motivo_bloqueo","fecha_bloqueo","bloqueado_por",
                 "rnc_normalizado","documentacion_completa","fecha_ultima_revision_documental",
                 "proxima_revision_documental","creado_por","actualizado_por","fecha_creacion","fecha_actualizacion")

    def __init__(self,*args,empresa=None,**kwargs):
        super().__init__(*args,empresa=empresa,**kwargs)
        if empresa is not None:self.instance.empresa=empresa
        self.fields["codigo"].required=False
        self.fields["codigo"].help_text="Opcional. SASTRE genera el código al guardar si se deja vacío."
        if not self.is_bound and self.instance and self.instance.rnc_identificacion:
            try:
                normalizada=normalizar_identificacion(self.instance.rnc_identificacion)
                self.initial["tipo_identificacion"]=inferir_tipo_identificacion(normalizada)
            except ValidationError:
                self.initial["tipo_identificacion"]="OTRO"

    def clean(self):
        cleaned=super().clean()
        identificacion=cleaned.get("rnc_identificacion","")
        tipo=cleaned.get("tipo_identificacion","")
        if not identificacion:
            if tipo:self.add_error("rnc_identificacion","Escriba la identificación seleccionada o deje ambos campos vacíos.")
            return cleaned
        try:normalizada=validar_identificacion(identificacion,tipo)
        except ValidationError as exc:
            self.add_error("rnc_identificacion",exc);return cleaned
        cleaned["rnc_identificacion"]=normalizada
        if self.empresa is not None:
            duplicado=Proveedor.objects.filter(empresa=self.empresa,rnc_normalizado=normalizada).exclude(pk=self.instance.pk).exists()
            if duplicado:self.add_error("rnc_identificacion","Ya existe un proveedor con esta identificación en la empresa activa.")
        return cleaned


def related_form(model,exclude=()):
    meta=type("Meta",(),{"model":model,"exclude":("empresa","creado_por","actualizado_por","fecha_creacion","fecha_actualizacion",*exclude)})
    return type(f"{model.__name__}Form",(ScopedForm,),{"Meta":meta})


ContactoProveedorForm=related_form(ContactoProveedor,("proveedor",))
DireccionProveedorForm=related_form(DireccionProveedor,("proveedor",))
ProductoProveedorForm=related_form(ProductoProveedor,("proveedor",))


class CuentaBancariaProveedorForm(ScopedForm):
    numero_cuenta=forms.CharField(widget=forms.PasswordInput(render_value=True),help_text="Se mostrará enmascarado por defecto.")
    class Meta:
        model=CuentaBancariaProveedor
        exclude=("empresa","proveedor","numero_enmascarado","verificada","fecha_verificacion","verificada_por",
                 "estado","motivo_rechazo","creado_por","actualizado_por","fecha_creacion","fecha_actualizacion")


ProveedorLegadoMapForm=related_form(ProveedorLegadoMap,("proveedor_nuevo","confirmado_por"))


class TransicionForm(forms.Form):
    motivo=forms.CharField(min_length=5,widget=forms.Textarea(attrs={"rows":3,"class":"form-control"}),label="Motivo")


class SolicitudCompraForm(ScopedForm):
    class Meta:
        model=SolicitudCompra
        fields=("titulo","descripcion_corta","area_solicitante","centro_costo","responsable_centro_costo","almacen_destino","proyecto_codigo","proyecto_nombre","tipo_compra","naturaleza","prioridad","origen_necesidad","es_urgente","compra_directa_propuesta","motivo_compra_directa","requiere_contrato","requiere_inspeccion","requiere_activo_fijo","requiere_entrega_parcial","recurrente","frecuencia_recurrencia","fecha_solicitud","fecha_necesaria","fecha_limite_proceso","periodo_presupuestario","moneda","disponibilidad_presupuestaria","referencia_presupuestaria","observacion_presupuestaria","proveedor_sugerido","justificacion_proveedor_sugerido","proveedor_exclusivo_declarado","motivo_exclusividad","justificacion","impacto_no_compra","alcance","observaciones_internas","observaciones_aprobadores","riesgos_identificados")
        widgets={"fecha_solicitud":forms.DateInput(attrs={"type":"date"}),"fecha_necesaria":forms.DateInput(attrs={"type":"date"}),"fecha_limite_proceso":forms.DateInput(attrs={"type":"date"})}
    def __init__(self,*args,empresa=None,**kwargs):
        super().__init__(*args,empresa=empresa,**kwargs)
        for name,model in {"centro_costo":CentroCosto,"almacen_destino":Almacen,"tipo_compra":TipoCompra}.items():
            self.fields[name].queryset=model.objects.filter(empresa=empresa,activo=True)
        self.fields["proveedor_sugerido"].queryset=Proveedor.objects.filter(empresa=empresa,estado=Proveedor.Estado.ACTIVO,bloqueado=False)

class DetalleSolicitudCompraForm(ScopedForm):
    class Meta:
        model=DetalleSolicitudCompra
        fields=("tipo_linea","producto","descripcion","especificacion_tecnica","cantidad","unidad_medida","factor_conversion","precio_unitario_estimado","descuento_porcentaje","descuento_monto","impuesto","fecha_necesaria_linea","almacen_destino","centro_costo","proveedor_sugerido","marca_referencia","modelo_referencia","permite_equivalente","justificacion_no_equivalente","observaciones")
        widgets={"fecha_necesaria_linea":forms.DateInput(attrs={"type":"date"})}
    def __init__(self,*args,empresa=None,**kwargs):
        super().__init__(*args,empresa=empresa,**kwargs)
        for name,model in {"almacen_destino":Almacen,"centro_costo":CentroCosto}.items(): self.fields[name].queryset=model.objects.filter(empresa=empresa,activo=True)
        self.fields["proveedor_sugerido"].queryset=Proveedor.objects.filter(empresa=empresa,estado=Proveedor.Estado.ACTIVO,bloqueado=False)

class MotivoSolicitudForm(forms.Form): motivo=forms.CharField(min_length=5,widget=forms.Textarea(attrs={"rows":3,"class":"form-control"}))
class FiltroSolicitudForm(forms.Form):
    q=forms.CharField(required=False);estado=forms.ChoiceField(required=False,choices=(("","Todos"),*SolicitudCompra.Estado.choices));prioridad=forms.ChoiceField(required=False,choices=(("","Todas"),*SolicitudCompra.Prioridad.choices));desde=forms.DateField(required=False,widget=forms.DateInput(attrs={"type":"date"}));hasta=forms.DateField(required=False,widget=forms.DateInput(attrs={"type":"date"}));urgentes=forms.BooleanField(required=False)

class RFQForm(ScopedForm):
    class Meta:
        model=ProcesoRFQ;fields=("titulo","objeto","descripcion","fecha_inicio","fecha_limite","entrega_requerida_desde","entrega_requerida_hasta","lugar_entrega","almacen_destino","incoterm","permite_oferta_parcial","permite_variantes","permite_equivalentes","requiere_garantia","requiere_muestra","requiere_visita_tecnica","confidencial","minimo_proveedores","minimo_ofertas_validas","condiciones_comerciales","instrucciones_proveedor","criterios_generales")
        widgets={x:forms.DateTimeInput(attrs={"type":"datetime-local"}) for x in ("fecha_inicio","fecha_limite")}
    def __init__(self,*a,empresa=None,**k):
        super().__init__(*a,empresa=empresa,**k);self.fields["almacen_destino"].queryset=Almacen.objects.filter(empresa=empresa,activo=True)
class CriterioRFQForm(ScopedForm):
    class Meta:model=CriterioEvaluacionRFQ;fields=("codigo","nombre","categoria","descripcion","peso_porcentaje","obligatorio","excluyente","metodo_evaluacion","orden")
class DetalleRFQForm(ScopedForm):
    class Meta:model=DetalleRFQ;fields=("descripcion","especificacion_tecnica","cantidad","unidad_medida","fecha_entrega_requerida","permite_equivalente","marca_referencia","modelo_referencia","requisitos_documentales","observaciones")
    def __init__(self,*a,empresa=None,**k):
        super().__init__(*a,empresa=empresa,**k);self.fields["unidad_medida"].queryset=UnidadMedida.objects.filter(empresa=empresa,activo=True)
class ReglaRFQForm(ScopedForm):
    class Meta:model=ReglaParticipacionRFQ;fields=("codigo","nombre","descripcion","tipo","obligatorio","excluyente","parametro_texto","parametro_decimal","parametro_entero","fecha_limite","orden")
class InvitacionRFQForm(forms.Form):
    proveedor=forms.ModelChoiceField(queryset=Proveedor.objects.none());contacto=forms.ModelChoiceField(queryset=ContactoProveedor.objects.none(),required=False)
    def __init__(self,*a,empresa=None,**k):
        super().__init__(*a,**k);self.fields["proveedor"].queryset=Proveedor.objects.filter(empresa=empresa,estado="ACTIVO",bloqueado=False);self.fields["contacto"].queryset=ContactoProveedor.objects.filter(empresa=empresa,activo=True)
class SolicitudExpedienteForm(forms.Form):
    solicitud=forms.ModelChoiceField(queryset=SolicitudCompra.objects.none())
    def __init__(self,*a,empresa=None,**k):super().__init__(*a,**k);self.fields["solicitud"].queryset=SolicitudCompra.objects.filter(empresa=empresa,estado="APROBADA",vinculos_expediente__isnull=True)
class ExtensionRFQForm(forms.Form):
    nueva_fecha=forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type":"datetime-local"}));motivo=forms.CharField(min_length=5,widget=forms.Textarea)
class ExpedienteForm(ScopedForm):
    class Meta:model=ExpedienteCompra;fields=("titulo","descripcion","responsable","centro_costo","tipo_compra","prioridad","observaciones")
    def __init__(self,*a,empresa=None,**k):
        super().__init__(*a,empresa=empresa,**k);self.fields["centro_costo"].queryset=CentroCosto.objects.filter(empresa=empresa,activo=True);self.fields["tipo_compra"].queryset=TipoCompra.objects.filter(empresa=empresa,activo=True)
class CambioContactoForm(forms.Form):
    contacto=forms.ModelChoiceField(queryset=ContactoProveedor.objects.none())
    def __init__(self,*a,empresa=None,proveedor=None,**k):super().__init__(*a,**k);self.fields["contacto"].queryset=ContactoProveedor.objects.filter(empresa=empresa,proveedor=proveedor,activo=True)
