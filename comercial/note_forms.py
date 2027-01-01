from django import forms
from django.utils import timezone


class GestionFiscalNotaForm(forms.Form):
    referencia = forms.CharField(max_length=120, label="Referencia de la gestión")
    resultado = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), label="Resultado documentado")
    procedencia = forms.CharField(
        max_length=120,
        label="Procedencia",
        help_text="Ej.: gestión manual documentada. No implica aceptación automática de la DGII.",
    )
    fecha_gestion = forms.DateTimeField(
        label="Fecha efectiva conocida",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        initial=timezone.now,
    )
    evidencia = forms.FileField(
        required=False,
        label="Soporte opcional",
        help_text="PDF, JPG o PNG; máximo 5 MB.",
        widget=forms.FileInput(attrs={"accept": ".pdf,.jpg,.jpeg,.png"}),
    )

    def clean_evidencia(self):
        archivo = self.cleaned_data.get("evidencia")
        if not archivo:
            return archivo
        extension = "." + archivo.name.rsplit(".", 1)[-1].lower() if "." in archivo.name else ""
        if extension not in {".pdf", ".jpg", ".jpeg", ".png"}:
            raise forms.ValidationError("El soporte debe ser PDF, JPG o PNG.")
        if archivo.size > 5 * 1024 * 1024:
            raise forms.ValidationError("El soporte no puede superar 5 MB.")
        return archivo


class ConfirmacionFiscalNotaForm(forms.Form):
    confirmar_manual = forms.BooleanField(
        label="Confirmo que la gestión fue verificada manualmente y que esto no representa una respuesta automática de la DGII."
    )
