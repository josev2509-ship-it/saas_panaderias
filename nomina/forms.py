from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from rrhh.models import Empleado

from .models import (
    AcumuladoInicialRegalia,
    AsignacionConceptoEmpleado,
    ConceptoNomina,
    LiquidacionLaboral,
    NovedadNomina,
    ParametroLegalNomina,
    PeriodoNomina,
    PlantillaDocumentoRRHH,
    PrestamoEmpleado,
    PagoNomina,
)
from tesoreria.models import (
    Caja,
    ConciliacionBancaria,
    CuentaBancariaEmpresa,
    LineaExtractoBancario,
    MovimientoTesoreria,
)
from .payroll_calendar import validar_configuracion_periodo


class TenantForm(forms.ModelForm):
    def __init__(self, *args, empresa=None, **kwargs):
        if empresa is None:
            raise ValueError("TenantForm requiere una empresa operativa.")
        self.empresa = empresa
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        for name in ("tipo", "empleado", "concepto", "periodo", "primera_nomina"):
            field = self.fields.get(name)
            if field is not None and hasattr(field, "queryset"):
                field.queryset = field.queryset.filter(empresa=empresa)


class PeriodoForm(TenantForm):
    class Meta:
        model = PeriodoNomina
        fields = (
            "tipo", "naturaleza", "empleados", "desde", "hasta", "ciclo", "quincena",
            "corte_novedades", "fecha_pago_prevista", "fecha_pago_efectiva",
            "calendario_version",
        )
        widgets = {
            "desde": forms.DateInput(attrs={"type": "date"}),
            "hasta": forms.DateInput(attrs={"type": "date"}),
            "ciclo": forms.DateInput(attrs={"type": "date"}),
            "corte_novedades": forms.DateInput(attrs={"type": "date"}),
            "fecha_pago_prevista": forms.DateInput(attrs={"type": "date"}),
            "fecha_pago_efectiva": forms.DateInput(attrs={"type": "date"}),
            "empleados": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["empleados"].queryset = self.fields["empleados"].queryset.filter(
            empresa=self.empresa, estado="ACTIVO"
        ).order_by("apellidos", "nombres")
        self.fields["empleados"].label = "Grupo de empleados"

    def clean(self):
        cleaned = super().clean()
        instance = self.instance
        for field in self.Meta.fields:
            if field != "empleados" and field in cleaned:
                setattr(instance, field, cleaned[field])
        instance.empresa = self.empresa
        try:
            validar_configuracion_periodo(instance, empleados=cleaned.get("empleados"))
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for field, messages in exc.message_dict.items():
                    for message in messages:
                        self.add_error(field if field in self.fields else None, message)
            else:
                self.add_error(None, exc)
        return cleaned


class ConceptoForm(TenantForm):
    class Meta:
        model = ConceptoNomina
        exclude = ("empresa", "creado_en")


class NovedadForm(TenantForm):
    class Meta:
        model = NovedadNomina
        exclude = ("empresa", "creado_en", "estado")

    def __init__(self, *args, naturaleza=None, **kwargs):
        super().__init__(*args, **kwargs)
        concept_type = {"INGRESO": "INGRESO", "DESCUENTO": "DEDUCCION"}.get(naturaleza)
        if concept_type:
            self.fields["concepto"].queryset = self.fields["concepto"].queryset.filter(tipo=concept_type)

    def clean_monto(self):
        amount = self.cleaned_data["monto"]
        if amount < 0:
            raise forms.ValidationError("El monto no puede ser negativo.")
        return amount


class LiquidacionForm(TenantForm):
    fecha_salida = forms.DateField(required=True, widget=forms.DateInput(attrs={"type": "date"}))
    tipo_terminacion = forms.ChoiceField(choices=(("DESAHUCIO", "Desahucio"), ("DESPIDO_INJUSTIFICADO", "Despido injustificado"), ("RENUNCIA", "Renuncia"), ("MUTUO_ACUERDO", "Mutuo acuerdo"), ("MATERNIDAD", "Protección por maternidad (revisión)"), ("FUERO_SINDICAL", "Fuero sindical (revisión)"), ("PROTECCION_ESPECIAL", "Otra protección especial (revisión)")))

    class Meta:
        model = LiquidacionLaboral
        fields = ("empleado", "fecha_salida", "tipo_terminacion")
        widgets = {"fecha_salida": forms.DateInput(attrs={"type": "date"})}


class PlantillaDocumentoForm(TenantForm):
    class Meta:
        model = PlantillaDocumentoRRHH
        exclude = ("empresa", "creado_en")


class PrestamoForm(TenantForm):
    class Meta:
        model = PrestamoEmpleado
        fields = ("tipo", "empleado", "fecha", "principal", "cuotas", "monto_cuota", "primera_nomina", "observacion", "documento_soporte", "estado")
        widgets = {"fecha": forms.DateInput(attrs={"type": "date"}), "observacion": forms.Textarea(attrs={"rows": 3})}

    def clean(self):
        data = super().clean()
        if data.get("principal") and data["principal"] <= 0:
            self.add_error("principal", "El monto debe ser mayor que cero.")
        if data.get("cuotas") and data["cuotas"] <= 0:
            self.add_error("cuotas", "Debe indicar al menos una cuota.")
        return data


class AsignacionConceptoForm(TenantForm):
    class Meta:
        model = AsignacionConceptoEmpleado
        fields = (
            "empleado", "concepto", "metodo_calculo", "base_calculo", "unidad",
            "distribucion", "importe", "tasa", "vigente_desde", "vigente_hasta",
            "fundamento", "soporte", "prioridad", "activo",
        )
        widgets = {
            "vigente_desde": forms.DateInput(attrs={"type": "date"}),
            "vigente_hasta": forms.DateInput(attrs={"type": "date"}),
            "fundamento": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["concepto"].queryset = self.fields["concepto"].queryset.filter(
            tipo="DEDUCCION", activo=True
        ).order_by("codigo")
        self.fields["empleado"].queryset = self.fields["empleado"].queryset.order_by(
            "apellidos", "nombres"
        )


class ParametroLegalManualForm(TenantForm):
    class Meta:
        model = ParametroLegalNomina
        fields = (
            "nombre", "vigente_desde", "vigente_hasta", "jurisdiccion", "regimen",
            "sfs_empleado", "afp_empleado", "sfs_empleador", "svds_empleador",
            "srl_fijo", "srl_variable", "infotep_empleador", "tope_sfs",
            "tope_svds", "tope_srl", "escala_isr", "instrumento", "articulo",
            "fuente_url", "publicado_en", "motivo", "activo",
        )
        widgets = {
            "vigente_desde": forms.DateInput(attrs={"type": "date"}),
            "vigente_hasta": forms.DateInput(attrs={"type": "date"}),
            "publicado_en": forms.DateInput(attrs={"type": "date"}),
            "motivo": forms.Textarea(attrs={"rows": 3}),
            "escala_isr": forms.Textarea(attrs={"rows": 8}),
        }

    def clean(self):
        data = super().clean()
        start, end = data.get("vigente_desde"), data.get("vigente_hasta")
        if not (data.get("motivo") or "").strip():
            self.add_error("motivo", "Documente el motivo de la versión manual.")
        if not data.get("fuente_url") and not (data.get("instrumento") or "").strip():
            self.add_error(None, "Documente la fuente URL o el instrumento que respalda la versión manual.")
        if start:
            end = end or start.replace(month=12, day=31)
            overlaps = ParametroLegalNomina.objects.filter(
                empresa=self.empresa, activo=True, vigente_desde__lte=end
            ).filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=start))
            if self.instance.pk:
                overlaps = overlaps.exclude(pk=self.instance.pk)
            if overlaps.filter(vigente_desde__gte=start).exists() or overlaps.count() > 1:
                self.add_error(None, "La vigencia se solapa de forma ambigua con una versión activa.")
        return data


class RegaliaCalculoForm(forms.Form):
    empleado = forms.ModelChoiceField(queryset=Empleado.objects.none())
    anio = forms.IntegerField(min_value=2000, max_value=2100)
    mejora_acordada = forms.DecimalField(max_digits=18, decimal_places=2, min_value=0, initial=0)
    proyectar_diciembre = forms.BooleanField(required=False)

    def __init__(self, *args, empresa=None, **kwargs):
        if empresa is None:
            raise ValueError("RegaliaCalculoForm requiere una empresa operativa.")
        super().__init__(*args, **kwargs)
        self.fields["empleado"].queryset = Empleado.objects.filter(empresa=empresa).order_by("apellidos", "nombres")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class AcumuladoInicialRegaliaForm(TenantForm):
    class Meta:
        model = AcumuladoInicialRegalia
        fields = (
            "empleado", "anio", "cobertura_desde", "cobertura_hasta",
            "importe_elegible", "descripcion_fuente", "soporte",
        )
        widgets = {
            "cobertura_desde": forms.DateInput(attrs={"type": "date"}),
            "cobertura_hasta": forms.DateInput(attrs={"type": "date"}),
        }


class AjusteRegaliaForm(forms.Form):
    importe_anterior = forms.DecimalField(max_digits=18, decimal_places=2, widget=forms.HiddenInput)
    importe = forms.DecimalField(label="Nuevo importe reconocido", max_digits=18, decimal_places=2, min_value=0)
    fecha = forms.DateField(widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    referencia = forms.CharField(max_length=40, label="Referencia de autorización")
    motivo = forms.CharField(min_length=5, max_length=100)


class PagoNominaForm(forms.Form):
    monto = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    fecha = forms.DateField(widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    metodo = forms.ChoiceField(choices=PagoNomina.METODOS)
    cuenta = forms.ModelChoiceField(queryset=CuentaBancariaEmpresa.objects.none(), required=False)
    caja = forms.ModelChoiceField(queryset=Caja.objects.none(), required=False)
    movimiento_existente = forms.ModelChoiceField(
        queryset=MovimientoTesoreria.objects.none(), required=False,
        help_text="Use esta opción solo cuando el egreso ya fue registrado en Tesorería.",
    )
    referencia = forms.CharField(max_length=100, required=False)
    clave_idempotencia = forms.CharField(max_length=180, widget=forms.HiddenInput)
    soporte = forms.FileField(required=False)

    def __init__(self, *args, empresa=None, obligacion=None, **kwargs):
        if empresa is None or obligacion is None:
            raise ValueError("PagoNominaForm requiere empresa y obligación.")
        self.empresa, self.obligacion = empresa, obligacion
        super().__init__(*args, **kwargs)
        self.fields["cuenta"].queryset = CuentaBancariaEmpresa.objects.filter(
            empresa=empresa, activa=True, moneda=obligacion.moneda
        )
        self.fields["cuenta"].label_from_instance = lambda item: f"{item.banco} · {item.numero_enmascarado}"
        self.fields["caja"].label_from_instance = lambda item: f"{item.codigo} · {item.nombre}"
        self.fields["movimiento_existente"].label_from_instance = (
            lambda item: f"#{item.pk} · {item.fecha:%d/%m/%Y} · {item.monto:,.2f} · {item.referencia}"
        )
        self.fields["caja"].queryset = Caja.objects.filter(
            empresa=empresa, moneda=obligacion.moneda
        )
        self.fields["movimiento_existente"].queryset = MovimientoTesoreria.objects.filter(
            empresa=empresa, tipo="EGRESO", cuenta__moneda=obligacion.moneda
        ) | MovimientoTesoreria.objects.filter(
            empresa=empresa, tipo="EGRESO", caja__moneda=obligacion.moneda
        )
        self.fields["movimiento_existente"].queryset = self.fields["movimiento_existente"].queryset.exclude(
            referencia__startswith="PAGO_NOMINA:"
        ).exclude(referencia__startswith="REMESA_NOMINA:").exclude(
            remesa_nomina__isnull=False
        ).exclude(aplicaciones_pago_nomina__origen="GENERADO")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean(self):
        data = super().clean()
        account, cash, movement = data.get("cuenta"), data.get("caja"), data.get("movimiento_existente")
        selected = sum(bool(item) for item in (account, cash, movement))
        if selected != 1:
            raise forms.ValidationError(
                "Seleccione exactamente una cuenta, caja o movimiento existente."
            )
        if movement:
            data["metodo"] = "MOVIMIENTO_EXISTENTE"
        elif data.get("metodo") == "MOVIMIENTO_EXISTENTE":
            self.add_error("movimiento_existente", "Seleccione el movimiento existente.")
        # El servicio bloquea el saldo y distingue un reintento de un sobrepago.
        return data


class ReversionPagoNominaForm(forms.Form):
    motivo = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), min_length=5)


class ConciliacionPagoNominaForm(forms.Form):
    conciliacion = forms.ModelChoiceField(queryset=ConciliacionBancaria.objects.none())
    linea_extracto = forms.ModelChoiceField(queryset=LineaExtractoBancario.objects.none())

    def __init__(self, *args, empresa=None, pago=None, **kwargs):
        if empresa is None or pago is None:
            raise ValueError("ConciliacionPagoNominaForm requiere empresa y pago.")
        super().__init__(*args, **kwargs)
        movimiento = pago.movimiento_tesoreria
        cuenta_id = getattr(movimiento, "cuenta_id", None)
        self.fields["conciliacion"].label_from_instance = (
            lambda item: f"#{item.pk} · {item.desde:%d/%m/%Y} – {item.hasta:%d/%m/%Y}"
        )
        self.fields["linea_extracto"].label_from_instance = (
            lambda item: f"#{item.pk} · {item.fecha:%d/%m/%Y} · {item.monto:,.2f} · {item.referencia}"
        )
        self.fields["conciliacion"].queryset = ConciliacionBancaria.objects.filter(
            empresa=empresa, cuenta_id=cuenta_id, estado="BORRADOR"
        )
        self.fields["linea_extracto"].queryset = LineaExtractoBancario.objects.filter(
            importacion__empresa=empresa,
            importacion__cuenta_id=cuenta_id,
            importacion__estado="CONFIRMADA",
            monto=-movimiento.monto,
            estado="PENDIENTE",
        )
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
