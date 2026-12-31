"""Preparación por pasos: los ModelChoiceField se acotan incluso en POST."""
from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from nomina.models import LiquidacionLaboral, RegaliaPascual
from .catalogo_gh import CAUSAS, CAMPOS_ORIGEN, CONTRATOS, OPCIONES_FIRMA, complementos
from .forms import SolicitudDocumentoForm
from .models import ConfiguracionDocumentalGH, ContratoEmpleado, Empleado, ParticipacionCapacitacion, SolicitudDocumentoRRHH, SolicitudVacacion, LicenciaEmpleado


class DesignacionForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionDocumentalGH
        fields = ("encargado", "cargo")

    def __init__(self, *args, empresa, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.empresa = empresa
        self.fields["encargado"].queryset = Empleado.objects.filter(
            empresa=empresa, estado="ACTIVO",
        ).order_by("apellidos", "nombres")
        self.fields["encargado"].label = "Encargado de Gestión Humana"


class SelectorContrato(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        fin = obj.fin.strftime("%d/%m/%Y") if obj.fin else "sin fin registrado"
        return (f"{obj.numero} · v{obj.version} · {obj.tipo} · "
                f"{obj.inicio:%d/%m/%Y} a {fin} · {obj.estado}")


def identificador(value):
    if str(value).isascii() and str(value).isdigit() and 0 < len(str(value)) < 19:
        return int(value)
    return None


class PrepararGH(SolicitudDocumentoForm):
    contrato = SelectorContrato(ContratoEmpleado.objects.none(), required=False,
                               label="Contrato del expediente · confirme número y versión")
    liquidacion = forms.ModelChoiceField(LiquidacionLaboral.objects.none(), required=False,
                                         label="Cálculo de prestaciones")
    aprobacion = forms.ModelChoiceField(SolicitudVacacion.objects.none(), required=False,
                                        label="Período aprobado y con respaldo de autorización")
    curso = forms.ModelChoiceField(ParticipacionCapacitacion.objects.none(), required=False,
                                   label="Participación con asistencia documentada")
    regalia = forms.ModelChoiceField(RegaliaPascual.objects.none(), required=False,
                                     label="Cálculo de Navidad")
    confirmar = forms.BooleanField(required=False, label="He cotejado el expediente, las condiciones y sus soportes.")
    revisar = forms.BooleanField(required=False, label="He revisado la causa temporal y el respaldo de esta versión.")

    def __init__(self, *args, empresa, consulta, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        self.instance.empresa = empresa
        self.campos_caso = []
        self.fields["empleado"].queryset = Empleado.objects.filter(empresa=empresa).order_by("apellidos", "nombres")
        self.fields["tipo"].choices = [("", "Seleccione un documento"), *SolicitudDocumentoRRHH.TIPOS]
        self.fields["pais_destino"].label = "País de destino"
        self.fields["destinatario"].label = "Misión consular"
        self.fields["entidad_financiera"].label = "Banco destinatario"
        self.fields["proposito"].label = "Finalidad solicitada"
        self.fields["proposito"].required = False
        tipo = self.modalidad = consulta.get("tipo", "")
        if tipo not in dict(SolicitudDocumentoRRHH.TIPOS):
            tipo = self.modalidad = ""
        emp = identificador(consulta.get("empleado"))
        self.seleccion = self.fields["empleado"].queryset.filter(pk=emp).first()
        for field, tipos in {
            "entidad_financiera": ("BANCARIA",), "destinatario": ("CONSULAR",),
            "pais_destino": ("CONSULAR",), "proposito": ("BANCARIA", "LABORAL", "CONSULAR"),
            "contrato": CONTRATOS, "revisar": ("TEMPORAL",),
            "aprobacion": ("VACACIONES", "LICENCIA"),
            "curso": ("CAPACITACION",), "liquidacion": ("LIQUIDACION",), "regalia": ("REGALIA",),
        }.items():
            if tipo not in tipos:
                self.fields.pop(field)
                continue
            fld = self.fields[field]
            if field in ("contrato", "liquidacion", "regalia"):
                fld.queryset = fld.queryset.model.objects.filter(
                    empresa=empresa, empleado=self.seleccion,
                ).order_by("-pk")
                if field == "liquidacion":
                    fld.label_from_instance = lambda x: f"Cálculo #{x.pk} · {x.fecha:%d/%m/%Y} · {x.estado}"
                if field == "regalia":
                    fld.label_from_instance = lambda x: f"{x.anio} · #{x.pk} · {x.estado}"
        if tipo in ("VACACIONES", "LICENCIA"):
            fuente = SolicitudVacacion if tipo == "VACACIONES" else LicenciaEmpleado
            self.fields["aprobacion"].queryset = fuente.objects.filter(
                empresa=empresa, empleado=self.seleccion, estado="APROBADA",
            ).order_by("-desde")
            self.fields["aprobacion"].label_from_instance = lambda x: f"#{x.pk} · {x.desde:%d/%m/%Y} a {x.hasta:%d/%m/%Y}"
        if tipo == "CAPACITACION":
            self.fields["curso"].queryset = ParticipacionCapacitacion.objects.filter(
                empleado=self.seleccion, capacitacion__empresa=empresa,
            ).select_related("capacitacion")
            self.fields["curso"].label_from_instance = lambda x: x.capacitacion.nombre
        if not tipo:
            self.fields.pop("confirmar")
        if tipo and tipo != "EXPEDIENTE":
            labels = complementos(tipo)
            if tipo in CONTRATOS:
                labels.update(CAMPOS_ORIGEN)
            for key, label in labels.items():
                field = forms.CharField(required=False, label=label, max_length=260)
                if key in {"representante_edad"}:
                    field = forms.IntegerField(required=False, min_value=1, max_value=125, label=label)
                elif key == "fecha_firma":
                    field = forms.DateField(required=False, label=label, widget=forms.DateInput(
                        attrs={"type": "date"}, format="%Y-%m-%d"))
                elif key == "causa_temporal_categoria":
                    field = forms.ChoiceField(required=False, label=label,
                                              choices=[("", "Seleccione el supuesto"), *CAUSAS.items()])
                elif key == "parte_huellas":
                    field = forms.ChoiceField(required=False, label=label, choices=OPCIONES_FIRMA)
                elif key in {"funciones_principales", "anexos_contrato", "causa_temporal_descripcion"}:
                    field = forms.CharField(required=False, label=label, max_length=6000,
                                            widget=forms.Textarea(attrs={"rows": 3}))
                if key.startswith("causa_temporal") and tipo != "TEMPORAL":
                    continue
                self.fields[key] = field
                self.campos_caso.append(key)
        for f in self.fields.values():
            if not isinstance(f.widget, forms.CheckboxInput):
                f.widget.attrs["class"] = "form-control"

    def datos(self):
        return {
            key: str(self.cleaned_data[key]) for key in self.campos_caso
            if self.cleaned_data.get(key) not in (None, "")
        }

    def clean(self):
        registro = super().clean()
        emp = registro.get("empleado")
        tipo = registro.get("tipo")
        for k in ("aprobacion", "contrato", "liquidacion", "regalia"):
            elegido = registro.get(k)
            if elegido and (elegido.empresa_id != self.empresa.pk or elegido.empleado != emp):
                self.add_error(k, "Seleccione un registro de la persona indicada.")
        if tipo == "TEMPORAL" and registro.get("revisar") and not registro.get("contrato"):
            self.add_error("contrato", "Seleccione el registro para revisar la causa.")
        return registro
