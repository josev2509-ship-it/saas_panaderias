from decimal import Decimal
from uuid import uuid4

from django import forms
from django.utils import timezone

from comercial.models import EntidadFactoring


class FactoringAgreementForm(forms.Form):
    entidad_factor = forms.ModelChoiceField(
        label="Entidad de factoring", queryset=EntidadFactoring.objects.none(),
        required=False, empty_label="Seleccionar o registrar debajo",
    )
    factor = forms.CharField(label="Nueva entidad (solo para alta)", max_length=180, required=False)
    identificacion_factor = forms.CharField(
        label="RNC / identificación", max_length=30, required=False
    )
    contacto_factor = forms.CharField(label="Contacto", max_length=180, required=False)
    monto_cedido = forms.DecimalField(
        label="Monto cedido", min_value=Decimal("0.01"), max_digits=18, decimal_places=2
    )
    modalidad_anticipo = forms.ChoiceField(
        label="Modalidad del anticipo",
        choices=(("PORCENTAJE", "Porcentaje"), ("MONTO_FIJO", "Monto fijo")),
    )
    porcentaje = forms.DecimalField(
        label="Porcentaje del anticipo",
        required=False,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        max_digits=5,
        decimal_places=2,
    )
    monto_anticipo = forms.DecimalField(
        label="Monto fijo acordado",
        required=False,
        min_value=Decimal("0"),
        max_digits=18,
        decimal_places=2,
    )
    referencia_contrato = forms.CharField(
        label="Contrato / acto de cesión", max_length=100, required=False
    )

    def __init__(self, *args, cuenta, **kwargs):
        super().__init__(*args, **kwargs)
        self.cuenta = cuenta
        self.fields["entidad_factor"].queryset = EntidadFactoring.objects.filter(
            empresa=cuenta.empresa, activa=True,
        )
        self.fields["monto_cedido"].widget.attrs.update(
            {"max": str(cuenta.saldo), "step": "0.01"}
        )
        self.fields["porcentaje"].widget.attrs["step"] = "0.01"
        self.fields["monto_anticipo"].widget.attrs["step"] = "0.01"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("entidad_factor"):
            if any(cleaned.get(k) for k in ("factor", "identificacion_factor", "contacto_factor")):
                self.add_error("factor", "Elija una entidad o registre una nueva, no ambas.")
        elif not cleaned.get("factor"):
            self.add_error("entidad_factor", "Seleccione una entidad o indique su nombre para el alta.")
        cedido = cleaned.get("monto_cedido")
        modalidad = cleaned.get("modalidad_anticipo")
        if cedido is not None and cedido > self.cuenta.saldo:
            self.add_error("monto_cedido", "El monto cedido excede el saldo pendiente.")

        if modalidad == "MONTO_FIJO":
            anticipo = cleaned.get("monto_anticipo")
            if anticipo is None:
                anticipo = Decimal("0")
            if cedido is not None and anticipo > cedido:
                self.add_error(
                    "monto_anticipo", "El anticipo fijo no puede exceder el monto cedido."
                )
            cleaned["monto_anticipo"] = anticipo
            cleaned["porcentaje"] = Decimal("0")
        elif modalidad == "PORCENTAJE":
            cleaned["porcentaje"] = cleaned.get("porcentaje") or Decimal("0")
            cleaned["monto_anticipo"] = Decimal("0")
        return cleaned

    def service_data(self):
        if not self.is_valid():
            raise ValueError("El formulario de factoring no es válido.")
        return {
            "entidad_factor_id": getattr(self.cleaned_data["entidad_factor"], "pk", None),
            "factor": self.cleaned_data["factor"],
            "identificacion_factor": self.cleaned_data["identificacion_factor"],
            "contacto_factor": self.cleaned_data["contacto_factor"],
            "monto": self.cleaned_data["monto_cedido"],
            "modalidad_anticipo": self.cleaned_data["modalidad_anticipo"],
            "porcentaje": self.cleaned_data["porcentaje"],
            "monto_anticipo": self.cleaned_data["monto_anticipo"],
            "referencia_contrato": self.cleaned_data["referencia_contrato"],
        }


class FactoringMovementForm(forms.Form):
    tipo = forms.ChoiceField(
        label="Movimiento",
        choices=(
            ("DEPOSITO", "Depósito recibido del factor"),
            ("PAGO_ESTADO", "Pago del Estado al factor"),
            ("LIBERACION_RESERVA", "Liberación de reserva"),
            ("DESCUENTO_EXTERNO", "Descuento externo documentado"),
        ),
    )
    monto = forms.DecimalField(
        label="Monto", min_value=Decimal("0.01"), max_digits=18, decimal_places=2
    )
    tasa_cambio = forms.DecimalField(
        label="Tasa de cobro documentada (pago del deudor en moneda extranjera)",
        min_value=Decimal("0.000001"), max_digits=18, decimal_places=6, required=False,
    )
    fecha_efectiva = forms.DateField(
        label="Fecha efectiva", widget=forms.DateInput(attrs={"type": "date"})
    )
    referencia = forms.CharField(
        label="Referencia bancaria / documental", max_length=100, required=False
    )
    observaciones = forms.CharField(
        label="Observaciones", max_length=500, required=False, widget=forms.Textarea
    )
    medio = forms.CharField(
        label="Medio / cuenta receptora", max_length=30, required=False
    )
    monto_anticipo = forms.DecimalField(
        label="Aplicado al anticipo", required=False, min_value=Decimal("0"),
        max_digits=18, decimal_places=2,
    )
    monto_remanente = forms.DecimalField(
        label="Aplicado al remanente", required=False, min_value=Decimal("0"),
        max_digits=18, decimal_places=2,
    )
    monto_reserva = forms.DecimalField(
        label="Aplicado a la reserva", required=False, min_value=Decimal("0"),
        max_digits=18, decimal_places=2,
    )
    monto_no_aplicado = forms.DecimalField(
        label="Pendiente de identificar", required=False, min_value=Decimal("0"),
        max_digits=18, decimal_places=2,
    )
    clave_idempotencia = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {})
        kwargs["initial"].setdefault("clave_idempotencia", uuid4().hex)
        super().__init__(*args, **kwargs)
        self.fields["monto"].widget.attrs["step"] = "0.01"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("tipo") != "DEPOSITO":
            for field in (
                "monto_anticipo", "monto_remanente", "monto_reserva",
                "monto_no_aplicado",
            ):
                if cleaned.get(field):
                    self.add_error(field, "El desglose solo corresponde a depósitos.")
        return cleaned


class FactoringSettlementTermsForm(forms.Form):
    modalidad_comision = forms.ChoiceField(
        label="Modalidad de comisión final",
        choices=(("MONTO_FIJO", "Monto fijo"), ("PORCENTAJE", "Porcentaje")),
    )
    base_comision = forms.DecimalField(
        label="Base explícita de comisión", min_value=Decimal("0.01"),
        max_digits=18, decimal_places=2,
    )
    tasa_comision = forms.DecimalField(
        label="Tasa final (%)", required=False, min_value=Decimal("0"),
        max_value=Decimal("100"), max_digits=9, decimal_places=4,
    )
    comision_final = forms.DecimalField(
        label="Comisión final fija", required=False, min_value=Decimal("0"),
        max_digits=18, decimal_places=2,
    )
    otras_deducciones_finales = forms.DecimalField(
        label="Otras deducciones definitivas respaldadas", min_value=Decimal("0"),
        max_digits=18, decimal_places=2, initial=Decimal("0"),
    )
    referencia = forms.CharField(label="Referencia / soporte", max_length=120)
    fecha_efectiva = forms.DateField(
        label="Fecha efectiva", widget=forms.DateInput(attrs={"type": "date"})
    )
    clave_idempotencia = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {})
        kwargs["initial"].setdefault("fecha_efectiva", timezone.localdate())
        kwargs["initial"].setdefault("clave_idempotencia", uuid4().hex)
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        modalidad = cleaned.get("modalidad_comision")
        if modalidad == "PORCENTAJE" and cleaned.get("tasa_comision") is None:
            self.add_error("tasa_comision", "Indique la tasa final.")
        if modalidad == "MONTO_FIJO" and cleaned.get("comision_final") is None:
            self.add_error("comision_final", "Indique el monto final fijo.")
        return cleaned


class FactoringCloseForm(forms.Form):
    version_esperada = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    confirmar = forms.BooleanField(
        label="Confirmo que revisé el cuadre y sus evidencias"
    )
    clave_idempotencia = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {})
        kwargs["initial"].setdefault("clave_idempotencia", uuid4().hex)
        super().__init__(*args, **kwargs)


class FactoringReopenForm(forms.Form):
    cierre_id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    motivo = forms.CharField(label="Motivo de reapertura", widget=forms.Textarea)
    clave_idempotencia = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {})
        kwargs["initial"].setdefault("clave_idempotencia", uuid4().hex)
        super().__init__(*args, **kwargs)


class FactoringReverseMovementForm(forms.Form):
    movimiento_id = forms.IntegerField(widget=forms.HiddenInput)
    motivo = forms.CharField(label="Motivo de reversión", widget=forms.Textarea)
    clave_idempotencia = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {})
        kwargs["initial"].setdefault("clave_idempotencia", uuid4().hex)
        super().__init__(*args, **kwargs)
