from django import forms
from django.core.exceptions import ValidationError

from .models import ConceptoNomina, LiquidacionLaboral, NovedadNomina, PeriodoNomina, PlantillaDocumentoRRHH, PrestamoEmpleado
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
