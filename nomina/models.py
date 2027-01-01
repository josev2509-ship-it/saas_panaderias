from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models


class Base(models.Model):
    empresa = models.ForeignKey("conduces.Empresa", on_delete=models.CASCADE)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class TipoNomina(Base):
    nombre = models.CharField(max_length=100)
    periodicidad = models.CharField(max_length=15)

    def __str__(self):
        return f"{self.nombre} · {self.periodicidad.capitalize()}"


class PeriodoNomina(Base):
    NATURALEZAS = [("ORDINARIA", "Ordinaria"), ("EXTRAORDINARIA", "Extraordinaria")]
    QUINCENAS = [(1, "Primera quincena"), (2, "Segunda quincena")]

    tipo = models.ForeignKey(TipoNomina, on_delete=models.PROTECT)
    desde = models.DateField()
    hasta = models.DateField()
    estado = models.CharField(max_length=15, default="ABIERTO")
    naturaleza = models.CharField(max_length=15, choices=NATURALEZAS, default="ORDINARIA")
    ciclo = models.DateField(null=True, blank=True, help_text="Primer día del mes de devengo.")
    quincena = models.PositiveSmallIntegerField(null=True, blank=True, choices=QUINCENAS)
    corte_novedades = models.DateField(null=True, blank=True)
    fecha_pago_prevista = models.DateField(null=True, blank=True)
    fecha_pago_efectiva = models.DateField(null=True, blank=True)
    calendario_version = models.CharField(max_length=40, blank=True)
    empleados = models.ManyToManyField(
        "rrhh.Empleado", blank=True, related_name="periodos_nomina_asignados",
        help_text="Vacío incluye todos los empleados elegibles de la empresa.",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(desde__lte=models.F("hasta")), name="nomina_periodo_rango_ck"),
            models.CheckConstraint(condition=models.Q(quincena__isnull=True) | models.Q(quincena__in=(1, 2)), name="nomina_periodo_quincena_ck"),
        ]

    def __str__(self):
        tramo = self.get_quincena_display() if self.quincena else self.tipo.periodicidad.capitalize()
        return f"{tramo} · {self.desde:%d/%m/%Y} – {self.hasta:%d/%m/%Y}"

    def clean(self):
        super().clean()
        if self.tipo_id and self.empresa_id and self.tipo.empresa_id != self.empresa_id:
            raise ValidationError({"tipo": "El tipo de nómina pertenece a otra empresa."})


class ConceptoNomina(Base):
    METODOS = [("FIJO", "Importe fijo"), ("PORCENTAJE", "Porcentaje"), ("REGLA", "Regla legal versionada")]
    BASES = [
        ("IMPORTE_EXPLICITO", "Importe explícito"),
        ("SALARIO_MENSUAL", "Salario mensual contractual"),
        ("ORDINARIO_MENSUAL", "Ordinario devengado mensual"),
        ("BASE_TSS", "Base cotizable de seguridad social"),
        ("BASE_ISR", "Ingreso gravado para ISR"),
        ("SALDO_CUOTA", "Saldo o cuota"),
    ]
    UNIDADES = [("MENSUAL", "Mensual"), ("QUINCENAL", "Por quincena"), ("CUOTA", "Por cuota"), ("ANUAL", "Anual"), ("UNICA", "Una sola vez")]
    DISTRIBUCIONES = [("AMBAS", "Ambas quincenas"), ("Q1", "Solo primera quincena"), ("Q2", "Solo segunda quincena")]

    codigo = models.CharField(max_length=20)
    nombre = models.CharField(max_length=120)
    tipo = models.CharField(max_length=12, choices=[("INGRESO", "Ingreso"), ("DEDUCCION", "Deducción"), ("APORTE", "Aporte")])
    gravable = models.BooleanField(default=False)
    cotiza_tss = models.BooleanField(default=False)
    cotiza_infotep = models.BooleanField(default=False)
    recurrencia = models.CharField(max_length=20, default="PERIODO")
    origen = models.CharField(max_length=30, default="CONFIGURACION")
    vigente_desde = models.DateField(null=True, blank=True)
    vigente_hasta = models.DateField(null=True, blank=True)
    activo = models.BooleanField(default=True)
    metodo_calculo = models.CharField(max_length=15, choices=METODOS, default="FIJO")
    base_calculo = models.CharField(max_length=25, choices=BASES, default="IMPORTE_EXPLICITO")
    unidad = models.CharField(max_length=15, choices=UNIDADES, default="QUINCENAL")
    distribucion = models.CharField(max_length=10, choices=DISTRIBUCIONES, default="AMBAS")
    tasa = models.DecimalField(max_digits=10, decimal_places=6, null=True, blank=True)
    importe_mensual = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    fundamento = models.TextField(blank=True)
    soporte_url = models.URLField(blank=True)
    limite_porcentaje = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)
    prioridad = models.PositiveIntegerField(default=100)
    aplica_ordinaria = models.BooleanField(default=True)
    aplica_extraordinaria = models.BooleanField(default=False)
    acumula_regalia = models.BooleanField(
        default=False,
        help_text="Incluye ingresos ordinarios de este concepto en la base anual de regalía.",
    )

    def clean(self):
        super().clean()
        if self.metodo_calculo == "PORCENTAJE" and self.tasa is None:
            raise ValidationError({"tasa": "El método porcentual requiere una tasa."})
        if self.metodo_calculo == "FIJO" and self.unidad == "MENSUAL" and self.importe_mensual is None:
            raise ValidationError({"importe_mensual": "La obligación mensual fija requiere un importe."})
        if self.vigente_desde and self.vigente_hasta and self.vigente_desde > self.vigente_hasta:
            raise ValidationError({"vigente_hasta": "La vigencia final no puede preceder a la inicial."})


class ReglaNomina(Base):
    concepto = models.ForeignKey(ConceptoNomina, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=1)
    condiciones = models.JSONField(default=dict)
    formula = models.JSONField(default=dict)
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True)


class ParametroLegalNomina(Base):
    """Versión inmutable de tasas y escalas aplicables a una fecha de nómina."""

    nombre = models.CharField(max_length=120)
    version = models.PositiveIntegerField(default=1)
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True, blank=True)
    sfs_empleado = models.DecimalField(max_digits=8, decimal_places=6)
    afp_empleado = models.DecimalField(max_digits=8, decimal_places=6)
    sfs_empleador = models.DecimalField(max_digits=8, decimal_places=6)
    svds_empleador = models.DecimalField(max_digits=8, decimal_places=6)
    srl_fijo = models.DecimalField(max_digits=8, decimal_places=6)
    srl_variable = models.DecimalField(max_digits=8, decimal_places=6, default=0)
    infotep_empleador = models.DecimalField(max_digits=8, decimal_places=6, default=0)
    tope_sfs = models.DecimalField(max_digits=18, decimal_places=2)
    tope_svds = models.DecimalField(max_digits=18, decimal_places=2)
    tope_srl = models.DecimalField(max_digits=18, decimal_places=2)
    escala_isr = models.JSONField(default=list)
    fuentes = models.JSONField(default=list)
    activo = models.BooleanField(default=True)
    jurisdiccion = models.CharField(max_length=10, default="DO")
    regimen = models.CharField(max_length=40, default="CONTRIBUTIVO_ORDINARIO")
    procedencia = models.CharField(max_length=15, choices=[("OFICIAL", "Oficial"), ("MANUAL", "Manual documentado")], default="OFICIAL")
    estado_verificacion = models.CharField(max_length=20, choices=[("VERIFICADO", "Verificado"), ("PENDIENTE", "Pendiente de revisión"), ("CONFLICTO", "Conflicto")], default="VERIFICADO")
    instrumento = models.CharField(max_length=120, blank=True)
    articulo = models.CharField(max_length=80, blank=True)
    fuente_url = models.URLField(blank=True)
    publicado_en = models.DateField(null=True, blank=True)
    consultado_en = models.DateTimeField(null=True, blank=True)
    evidencia_hash = models.CharField(max_length=64, blank=True)
    extraccion_version = models.CharField(max_length=40, blank=True)
    motivo = models.TextField(blank=True)
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="parametros_nomina_registrados")
    contenido_hash = models.CharField(max_length=64, blank=True)
    adoptado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-vigente_desde", "-version")
        constraints = [models.UniqueConstraint(fields=("empresa", "version"), name="nomina_param_legal_empresa_version_uniq")]

    def clean(self):
        super().clean()
        if self.vigente_hasta and self.vigente_desde > self.vigente_hasta:
            raise ValidationError({"vigente_hasta": "La vigencia final no puede preceder a la inicial."})


class ConsultaParametroOficial(Base):
    ESTADOS = [("EN_PROCESO", "En proceso"), ("OK", "Completada"), ("PARCIAL", "Parcial"), ("ERROR", "Error"), ("APLICADA", "Aplicada")]
    estado = models.CharField(max_length=15, choices=ESTADOS, default="EN_PROCESO")
    iniciada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="consultas_parametros_nomina")
    completada_en = models.DateTimeField(null=True, blank=True)
    mensaje = models.TextField(blank=True)
    version_base = models.PositiveIntegerField(null=True, blank=True)
    resumen = models.JSONField(default=dict)


class PropuestaParametroOficial(models.Model):
    ESTADOS = [("PENDIENTE", "Pendiente"), ("SIN_CAMBIOS", "Sin cambios"), ("CONFLICTO", "Conflicto"), ("APLICADA", "Aplicada"), ("ERROR", "Error")]
    consulta = models.ForeignKey(ConsultaParametroOficial, on_delete=models.CASCADE, related_name="propuestas")
    fuente = models.CharField(max_length=20)
    documento = models.CharField(max_length=120)
    fuente_url = models.URLField()
    vigente_desde = models.DateField()
    payload = models.JSONField(default=dict)
    contenido_hash = models.CharField(max_length=64)
    evidencia_hash = models.CharField(max_length=64)
    estado = models.CharField(max_length=15, choices=ESTADOS, default="PENDIENTE")
    mensaje = models.TextField(blank=True)
    parametro_aplicado = models.ForeignKey(ParametroLegalNomina, on_delete=models.PROTECT, null=True, blank=True, related_name="propuestas_origen")
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("consulta", "fuente", "contenido_hash"), name="nomina_propuesta_fuente_hash_uniq")]


class NovedadNomina(Base):
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT)
    concepto = models.ForeignKey(ConceptoNomina, on_delete=models.PROTECT)
    periodo = models.ForeignKey(PeriodoNomina, on_delete=models.PROTECT)
    monto = models.DecimalField(max_digits=18, decimal_places=2, validators=[MinValueValidator(0)])
    estado = models.CharField(max_length=15, default="APROBADA")


class AsignacionConceptoEmpleado(Base):
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT, related_name="asignaciones_nomina")
    concepto = models.ForeignKey(ConceptoNomina, on_delete=models.PROTECT, related_name="asignaciones_empleado")
    metodo_calculo = models.CharField(max_length=15, choices=ConceptoNomina.METODOS, default="FIJO")
    base_calculo = models.CharField(max_length=25, choices=ConceptoNomina.BASES, default="IMPORTE_EXPLICITO")
    unidad = models.CharField(max_length=15, choices=ConceptoNomina.UNIDADES, default="MENSUAL")
    distribucion = models.CharField(max_length=10, choices=ConceptoNomina.DISTRIBUCIONES, default="AMBAS")
    importe = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    tasa = models.DecimalField(max_digits=10, decimal_places=6, null=True, blank=True)
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True, blank=True)
    fundamento = models.TextField(blank=True)
    soporte = models.FileField(upload_to="nomina/descuentos/", blank=True)
    prioridad = models.PositiveIntegerField(default=100)
    activo = models.BooleanField(default=True)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="asignaciones_nomina_creadas")

    class Meta:
        constraints = [models.UniqueConstraint(fields=("empresa", "empleado", "concepto", "vigente_desde"), name="nomina_asignacion_concepto_vigencia_uniq")]

    def clean(self):
        super().clean()
        errores = {}
        if self.empleado_id and self.empresa_id and self.empleado.empresa_id != self.empresa_id:
            errores["empleado"] = "El empleado pertenece a otra empresa."
        if self.concepto_id and self.empresa_id and self.concepto.empresa_id != self.empresa_id:
            errores["concepto"] = "El concepto pertenece a otra empresa."
        if self.concepto_id and self.concepto.tipo != "DEDUCCION":
            errores["concepto"] = "La asignación mensual solo admite conceptos de deducción."
        if self.unidad != "MENSUAL":
            errores["unidad"] = "Este flujo configura obligaciones mensuales; use novedades para importes únicos o por período."
        if self.metodo_calculo == "FIJO" and self.importe is None:
            errores["importe"] = "Indique el importe mensual."
        if self.metodo_calculo == "PORCENTAJE" and self.tasa is None:
            errores["tasa"] = "Indique la tasa porcentual."
        if self.metodo_calculo == "PORCENTAJE" and self.tasa is not None and self.concepto_id and self.concepto.limite_porcentaje is not None and self.tasa > self.concepto.limite_porcentaje:
            errores["tasa"] = "La tasa excede el límite documentado del concepto."
        if self.vigente_hasta and self.vigente_desde > self.vigente_hasta:
            errores["vigente_hasta"] = "La vigencia final no puede preceder a la inicial."
        if not self.fundamento.strip():
            errores["fundamento"] = "Documente el fundamento de la deducción particular."
        if self.empresa_id and self.empleado_id and self.concepto_id and self.vigente_desde:
            end = self.vigente_hasta or date.max
            overlaps = type(self).objects.filter(
                empresa_id=self.empresa_id,
                empleado_id=self.empleado_id,
                concepto_id=self.concepto_id,
                activo=True,
                vigente_desde__lte=end,
            ).filter(models.Q(vigente_hasta__isnull=True) | models.Q(vigente_hasta__gte=self.vigente_desde))
            if self.pk:
                overlaps = overlaps.exclude(pk=self.pk)
            if overlaps.exists():
                errores["vigente_desde"] = "Existe otra asignación activa solapada para este concepto y empleado."
        if errores:
            raise ValidationError(errores)


class ObligacionMensualNomina(Base):
    ESTADOS = [("PLANIFICADA", "Planificada"), ("CONCILIADA", "Conciliada"), ("REVISION", "Requiere revisión")]
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT, related_name="obligaciones_mensuales_nomina")
    concepto = models.ForeignKey(ConceptoNomina, on_delete=models.PROTECT)
    asignacion = models.ForeignKey(AsignacionConceptoEmpleado, on_delete=models.PROTECT, null=True, blank=True, related_name="obligaciones")
    ciclo = models.DateField()
    identidad = models.CharField(max_length=80)
    importe_mensual = models.DecimalField(max_digits=18, decimal_places=2)
    programado_q1 = models.DecimalField(max_digits=18, decimal_places=2)
    programado_q2 = models.DecimalField(max_digits=18, decimal_places=2)
    distribucion = models.CharField(max_length=10, choices=ConceptoNomina.DISTRIBUCIONES)
    estado = models.CharField(max_length=15, choices=ESTADOS, default="PLANIFICADA")
    version = models.PositiveIntegerField(default=1)
    snapshot = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("empresa", "empleado", "ciclo", "identidad"), name="nomina_obligacion_mensual_identidad_uniq"),
            models.CheckConstraint(condition=models.Q(importe_mensual__gte=0), name="nomina_obligacion_importe_positivo_ck"),
        ]


class AplicacionObligacionNomina(models.Model):
    ESTADOS = [("PROVISIONAL", "Provisional"), ("APLICADA", "Aplicada"), ("REVERSADA", "Reversada")]
    obligacion = models.ForeignKey(ObligacionMensualNomina, on_delete=models.PROTECT, related_name="aplicaciones")
    nomina = models.ForeignKey("Nomina", on_delete=models.PROTECT, related_name="aplicaciones_obligaciones")
    detalle = models.ForeignKey("DetalleNominaEmpleado", on_delete=models.PROTECT, null=True, blank=True, related_name="aplicaciones_obligaciones")
    quincena = models.PositiveSmallIntegerField()
    programado = models.DecimalField(max_digits=18, decimal_places=2)
    aplicado = models.DecimalField(max_digits=18, decimal_places=2)
    estado = models.CharField(max_length=15, choices=ESTADOS, default="PROVISIONAL")
    clave_operacion = models.CharField(max_length=120)
    snapshot = models.JSONField(default=dict)
    aplicado_en = models.DateTimeField(null=True, blank=True)
    revertido_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("obligacion", "nomina"), name="nomina_aplicacion_obligacion_nomina_uniq"),
            models.UniqueConstraint(fields=("clave_operacion",), name="nomina_aplicacion_obligacion_clave_uniq"),
        ]


class PrestamoEmpleado(Base):
    TIPOS = [("PRESTAMO", "Préstamo"), ("ADELANTO", "Adelanto"), ("UNICO", "Descuento único"), ("RECURRENTE", "Descuento recurrente"), ("OTRO", "Otro")]
    ESTADOS = [("BORRADOR", "Borrador"), ("ACTIVO", "Activo"), ("PAGADO", "Pagado"), ("SUSPENDIDO", "Suspendido"), ("CANCELADO", "Cancelado")]
    codigo = models.CharField(max_length=30, blank=True)
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT, related_name="prestamos_descuentos")
    tipo = models.CharField(max_length=15, choices=TIPOS, default="PRESTAMO")
    fecha = models.DateField(null=True, blank=True)
    principal = models.DecimalField(max_digits=18, decimal_places=2)
    saldo = models.DecimalField(max_digits=18, decimal_places=2)
    cuotas = models.PositiveIntegerField()
    monto_cuota = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    primera_nomina = models.ForeignKey("PeriodoNomina", on_delete=models.PROTECT, null=True, blank=True)
    observacion = models.TextField(blank=True)
    documento_soporte = models.FileField(upload_to="nomina/prestamos/", blank=True)
    estado = models.CharField(max_length=15, choices=ESTADOS, default="BORRADOR")

    class Meta:
        constraints = [models.UniqueConstraint(fields=("empresa", "codigo"), name="nomina_prestamo_empresa_codigo_uniq")]


class CuotaPrestamoEmpleado(models.Model):
    prestamo = models.ForeignKey(PrestamoEmpleado, on_delete=models.CASCADE, related_name="cuotas_detalle")
    numero = models.PositiveIntegerField()
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    pagada = models.BooleanField(default=False)
    nomina = models.ForeignKey("Nomina", on_delete=models.PROTECT, null=True, blank=True, related_name="cuotas_prestamos")
    fecha = models.DateField(null=True, blank=True)
    saldo_anterior = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    saldo_posterior = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    estado = models.CharField(max_length=15, default="PROVISIONAL", choices=[("PROVISIONAL","Provisional"),("APLICADA","Aplicada"),("REVERSADA","Reversada")])
    periodo_clave = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("prestamo", "nomina"), condition=models.Q(nomina__isnull=False), name="nomina_cuota_prestamo_nomina_uniq"),
            models.UniqueConstraint(fields=("prestamo", "periodo_clave"), condition=~models.Q(periodo_clave=""), name="nomina_cuota_prestamo_periodo_uniq"),
        ]


class EmbargoEmpleado(Base):
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT)
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    saldo = models.DecimalField(max_digits=18, decimal_places=2)
    referencia = models.CharField(max_length=80)


class Nomina(Base):
    numero = models.CharField(max_length=30)
    periodo = models.OneToOneField(PeriodoNomina, on_delete=models.PROTECT)
    estado = models.CharField(max_length=15, default="BORRADOR")
    total_ingresos = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_deducciones = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_neto = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_afp = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_sfs = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_isr = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_otros_descuentos = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_aportes_patronales = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    snapshot_reglas = models.JSONField(default=dict)
    requiere_revision = models.BooleanField(default=False)


class ReferenciaSalarioCiclo(Base):
    """Base mensual congelada que comparten las dos quincenas ordinarias."""

    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT, related_name="referencias_salario_nomina")
    ciclo = models.DateField()
    salario_mensual = models.DecimalField(max_digits=18, decimal_places=2)
    frecuencia_salario = models.CharField(max_length=20)
    frecuencia_pago = models.CharField(max_length=20)
    moneda = models.CharField(max_length=3, default="DOP")
    calendario_version = models.CharField(max_length=40)
    regla_reparto_version = models.CharField(max_length=40)
    contrato = models.ForeignKey("rrhh.ContratoEmpleado", on_delete=models.PROTECT, null=True, blank=True)
    origen = models.CharField(max_length=20, default="EMPLEADO")
    snapshot_origen = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("empresa", "empleado", "ciclo"), name="nomina_ref_salario_ciclo_uniq"),
            models.CheckConstraint(condition=models.Q(salario_mensual__gt=0), name="nomina_ref_salario_positivo_ck"),
        ]


class DetalleNominaEmpleado(models.Model):
    nomina = models.ForeignKey(Nomina, on_delete=models.CASCADE, related_name="detalles")
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT)
    ingresos = models.DecimalField(max_digits=18, decimal_places=2)
    deducciones = models.DecimalField(max_digits=18, decimal_places=2)
    aportes = models.DecimalField(max_digits=18, decimal_places=2)
    neto = models.DecimalField(max_digits=18, decimal_places=2)
    salario_periodo = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    horas_extra = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    otros_ingresos = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    afp_empleado = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    sfs_empleado = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    isr = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    otros_descuentos = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    sfs_empleador = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    svds_empleador = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    srl_empleador = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    infotep_empleador = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    snapshot = models.JSONField(default=dict)
    alerta = models.CharField(max_length=250, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("nomina", "empleado"), name="nomina_detalle_empleado_uniq")]


class IncidenciaCalculoNomina(models.Model):
    nomina = models.ForeignKey(Nomina, on_delete=models.CASCADE, related_name="incidencias_calculo")
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT, null=True, blank=True)
    codigo = models.CharField(max_length=40)
    mensaje = models.CharField(max_length=300)
    bloqueante = models.BooleanField(default=True)
    snapshot = models.JSONField(default=dict)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("nomina", "empleado", "codigo"), name="nomina_incidencia_calculo_uniq"),
        ]


class LineaDetalleNomina(models.Model):
    detalle = models.ForeignKey(DetalleNominaEmpleado, on_delete=models.CASCADE, related_name="lineas")
    concepto = models.ForeignKey(ConceptoNomina, on_delete=models.PROTECT)
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    snapshot = models.JSONField(default=dict)


class ReciboNomina(models.Model):
    detalle = models.OneToOneField(DetalleNominaEmpleado, on_delete=models.PROTECT)
    numero = models.CharField(max_length=30)
    archivo = models.FileField(upload_to="nomina/recibos/", blank=True)
    snapshot = models.JSONField(default=dict)
    contenido_hash = models.CharField(max_length=64, blank=True)
    generado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="recibos_nomina_generados",
    )
    generado_en = models.DateTimeField(auto_now=True)


class LiquidacionLaboral(Base):
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT)
    fecha = models.DateField()
    fecha_salida = models.DateField(null=True, blank=True)
    tipo_terminacion = models.CharField(max_length=30, default="DESAHUCIO")
    salario_promedio = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    salario_diario = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=18, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    estado = models.CharField(max_length=20, default="BORRADOR")
    requiere_revision = models.BooleanField(default=False)
    motivo_revision = models.CharField(max_length=250, blank=True)
    snapshot = models.JSONField(default=dict)


class PrestacionLaboral(models.Model):
    liquidacion = models.ForeignKey(LiquidacionLaboral, on_delete=models.CASCADE, related_name="prestaciones")
    tipo = models.CharField(max_length=30)
    dias = models.DecimalField(max_digits=8, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    base = models.DecimalField(max_digits=18, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    formula = models.CharField(max_length=250, blank=True)
    referencia_legal = models.CharField(max_length=120, blank=True)
    monto = models.DecimalField(max_digits=18, decimal_places=2, validators=[MinValueValidator(0)])


class PlantillaDocumentoRRHH(Base):
    TIPOS = [("VOLANTE", "Volante de pago"), ("NOMINA", "Resumen de nómina"), ("PRESTACIONES", "Cálculo de prestaciones"), ("LIQUIDACION", "Carta de liquidación"), ("LABORAL", "Carta laboral"), ("CONSULAR", "Carta consular"), ("BANCARIA", "Carta bancaria"), ("CONTRATO", "Contrato por tiempo indefinido (fijo)"), ("ANEXO", "Anexo de funciones")]
    TIPOS += [("TEMPORAL", "Contrato por cierto tiempo (temporal)"), ("EXPEDIENTE", "Ficha privada"), ("REGALIA", "Salario de Navidad"), ("CAPACITACION", "Constancia de capacitación"), ("VACACIONES", "Constancia de vacaciones aprobadas"), ("LICENCIA", "Constancia de permiso o licencia aprobado")]
    tipo = models.CharField(max_length=20, choices=TIPOS)
    encabezado = models.TextField(blank=True)
    firmante = models.CharField(max_length=150, blank=True)
    cargo_firmante = models.CharField(max_length=150, blank=True)
    pie = models.TextField(blank=True)
    cuerpo = models.TextField(blank=True)
    activo = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("empresa", "tipo"), name="nomina_plantilla_tipo_uniq")]


class RegaliaPascual(Base):
    ESTADOS = [("CALCULADA", "Calculada"), ("APROBADA", "Aprobada"), ("PENDIENTE_PAGO", "Pendiente de pago"), ("PAGADA", "Pagada")]
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT)
    anio = models.PositiveIntegerField()
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="CALCULADA")
    base_devengada = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    base_inicial = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    base_proyectada = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_base = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    duodecima = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    mejora_acordada = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_reconocido = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total_pagado = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    cobertura_desde = models.DateField(null=True, blank=True)
    cobertura_hasta = models.DateField(null=True, blank=True)
    regla_version = models.CharField(max_length=40, default="REGALIA_ORDINARIA_ANUAL_V1")
    tratamiento_fiscal_version = models.CharField(max_length=40, default="REGALIA_FISCAL_PENDIENTE_V1")
    requiere_revision = models.BooleanField(default=False)
    motivo_revision = models.TextField(blank=True)
    snapshot = models.JSONField(default=dict)
    aprobado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="regalias_aprobadas")
    aprobado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("empresa", "empleado", "anio"), name="nomina_regalia_empresa_empleado_anio_uniq")]

    @property
    def pendiente_pago(self):
        if hasattr(self, "obligacion_pago"):
            return max(self.obligacion_pago.saldo_pendiente, 0)
        return max(self.total_reconocido - self.total_pagado, 0)


class AcumuladoInicialRegalia(Base):
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT, related_name="acumulados_iniciales_regalia")
    anio = models.PositiveIntegerField()
    cobertura_desde = models.DateField()
    cobertura_hasta = models.DateField()
    importe_elegible = models.DecimalField(max_digits=18, decimal_places=2)
    descripcion_fuente = models.CharField(max_length=200)
    soporte = models.FileField(upload_to="nomina/regalia/acumulados/", blank=True)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="acumulados_regalia_creados")

    class Meta:
        constraints = [models.UniqueConstraint(fields=("empresa", "empleado", "anio", "cobertura_desde", "cobertura_hasta"), name="nomina_acumulado_regalia_cobertura_uniq")]

    def clean(self):
        super().clean()
        if self.cobertura_desde > self.cobertura_hasta:
            raise ValidationError({"cobertura_hasta": "La cobertura final no puede preceder a la inicial."})
        if self.cobertura_desde.year != self.anio or self.cobertura_hasta.year != self.anio:
            raise ValidationError({"anio": "La cobertura debe permanecer dentro del ejercicio."})
        if self.empleado_id and self.empresa_id and self.empleado.empresa_id != self.empresa_id:
            raise ValidationError({"empleado": "El empleado pertenece a otra empresa."})


class FuenteRegaliaPascual(models.Model):
    TIPOS = [("NOMINA", "Nómina"), ("ACUMULADO_INICIAL", "Acumulado inicial"), ("PROYECCION", "Proyección")]
    regalia = models.ForeignKey(RegaliaPascual, on_delete=models.CASCADE, related_name="fuentes_detalle")
    tipo = models.CharField(max_length=20, choices=TIPOS)
    clave_fuente = models.CharField(max_length=120)
    cobertura_desde = models.DateField()
    cobertura_hasta = models.DateField()
    importe_elegible = models.DecimalField(max_digits=18, decimal_places=2)
    snapshot = models.JSONField(default=dict)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("regalia", "clave_fuente"), name="nomina_fuente_regalia_clave_uniq")]


class ObligacionPagoNomina(Base):
    ORIGENES = [("NOMINA", "Nómina ordinaria"), ("REGALIA", "Regalía pascual")]
    ESTADOS = [
        ("PENDIENTE", "Pendiente"),
        ("PARCIAL", "Parcialmente pagada"),
        ("PAGADA", "Pagada"),
        ("SIN_DESEMBOLSO", "Sin desembolso al empleado"),
        ("EXCESO", "Exceso por resolver"),
        ("BLOQUEADA", "Bloqueada"),
        ("REVERSADA", "Devengo revertido"),
    ]

    empleado = models.ForeignKey(
        "rrhh.Empleado", on_delete=models.PROTECT, related_name="obligaciones_pago_nomina"
    )
    origen_tipo = models.CharField(max_length=10, choices=ORIGENES)
    detalle_nomina = models.OneToOneField(
        DetalleNominaEmpleado, on_delete=models.PROTECT, null=True, blank=True,
        related_name="obligacion_pago",
    )
    regalia = models.OneToOneField(
        RegaliaPascual, on_delete=models.PROTECT, null=True, blank=True,
        related_name="obligacion_pago",
    )
    moneda = models.ForeignKey("catalogos.MonedaEmpresa", on_delete=models.PROTECT)
    importe_reconocido = models.DecimalField(max_digits=18, decimal_places=2)
    importe_pagado = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    estado = models.CharField(max_length=15, choices=ESTADOS, default="PENDIENTE")
    snapshot = models.JSONField(default=dict)
    asiento_reconocimiento_id = models.PositiveBigIntegerField(null=True, blank=True)
    provision_reconocida = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    diferencia_reconocida = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    incidencia = models.TextField(blank=True)
    reconocida_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="obligaciones_nomina_reconocidas",
    )
    reconocida_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(origen_tipo="NOMINA", detalle_nomina__isnull=False, regalia__isnull=True)
                    | models.Q(origen_tipo="REGALIA", detalle_nomina__isnull=True, regalia__isnull=False)
                ),
                name="nomina_obligacion_pago_origen_xor_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(importe_reconocido__gte=0),
                name="nomina_obligacion_reconocido_no_neg_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(importe_pagado__gte=0),
                name="nomina_obligacion_pagado_no_neg_ck",
            ),
        ]
        permissions = [
            ("reconocer_obligacion_pago", "Puede reconocer obligaciones de nómina"),
        ]

    @property
    def saldo_pendiente(self):
        if self.estado == "REVERSADA":
            return Decimal("0.00")
        return self.importe_reconocido - self.retencion_documentada - self.importe_pagado

    @property
    def retencion_documentada(self):
        # El efectivo y la retención son dos magnitudes distintas. El derecho bruto no se reescribe.
        return Decimal(self.snapshot.get("retencion_documentada", "0.00"))

    @property
    def fecha_ultimo_pago(self):
        return self.pagos.filter(estado="EFECTIVO").order_by("-fecha", "-pk").values_list("fecha", flat=True).first()

    @property
    def importe_reversado(self):
        return self.pagos.filter(estado="REVERSADO").aggregate(
            total=models.Sum("monto", default=0)
        )["total"]


class PagoNomina(Base):
    METODOS = [
        ("TRANSFERENCIA", "Transferencia"),
        ("CHEQUE", "Cheque"),
        ("EFECTIVO", "Efectivo"),
        ("MOVIMIENTO_EXISTENTE", "Movimiento de tesorería existente"),
    ]
    ESTADOS = [("EFECTIVO", "Efectivo"), ("REVERSADO", "Reversado")]

    obligacion = models.ForeignKey(
        ObligacionPagoNomina, on_delete=models.PROTECT, related_name="pagos"
    )
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    fecha = models.DateField()
    moneda = models.ForeignKey("catalogos.MonedaEmpresa", on_delete=models.PROTECT)
    metodo = models.CharField(max_length=24, choices=METODOS)
    cuenta = models.ForeignKey(
        "tesoreria.CuentaBancariaEmpresa", on_delete=models.PROTECT,
        null=True, blank=True, related_name="pagos_nomina",
    )
    caja = models.ForeignKey(
        "tesoreria.Caja", on_delete=models.PROTECT,
        null=True, blank=True, related_name="pagos_nomina",
    )
    movimiento_tesoreria = models.ForeignKey(
        "tesoreria.MovimientoTesoreria", on_delete=models.PROTECT,
        null=True, blank=True, related_name="pagos_nomina_aplicados",
    )
    movimiento_reverso = models.ForeignKey(
        "tesoreria.MovimientoTesoreria", on_delete=models.PROTECT,
        null=True, blank=True, related_name="reversos_pago_nomina",
    )
    referencia = models.CharField(max_length=100, blank=True)
    soporte = models.FileField(upload_to="nomina/pagos/soportes/", blank=True)
    clave_idempotencia = models.CharField(max_length=180)
    contenido_hash = models.CharField(max_length=64)
    estado = models.CharField(max_length=15, choices=ESTADOS, default="EFECTIVO")
    asiento_pago_id = models.PositiveBigIntegerField(null=True, blank=True)
    asiento_reverso_id = models.PositiveBigIntegerField(null=True, blank=True)
    documento_id = models.PositiveBigIntegerField(null=True, blank=True)
    documento_hash = models.CharField(max_length=64, blank=True)
    documento_generado_en = models.DateTimeField(null=True, blank=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="pagos_nomina_registrados"
    )
    registrado_en = models.DateTimeField(auto_now_add=True)
    reversado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="pagos_nomina_reversados",
    )
    reversado_en = models.DateTimeField(null=True, blank=True)
    motivo_reversion = models.TextField(blank=True)
    snapshot = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("empresa", "clave_idempotencia"), name="nomina_pago_empresa_idem_uniq"
            ),
            models.CheckConstraint(condition=models.Q(monto__gt=0), name="nomina_pago_monto_positivo_ck"),
        ]
        permissions = [
            ("registrar_pago_nomina", "Puede registrar pagos de nómina"),
            ("asociar_pago_nomina", "Puede asociar pagos de tesorería existentes"),
            ("revertir_pago_nomina", "Puede revertir pagos de nómina"),
            ("conciliar_pago_nomina", "Puede conciliar pagos de nómina"),
            ("generar_comprobante_pago_nomina", "Puede generar comprobantes de pago de nómina"),
        ]


class AplicacionMovimientoPagoNomina(models.Model):
    pago = models.OneToOneField(
        PagoNomina, on_delete=models.PROTECT, related_name="aplicacion_movimiento"
    )
    movimiento = models.ForeignKey(
        "tesoreria.MovimientoTesoreria", on_delete=models.PROTECT,
        related_name="aplicaciones_pago_nomina",
    )
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    origen = models.CharField(
        max_length=12, choices=[("GENERADO", "Generado"), ("EXISTENTE", "Existente")]
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(monto__gt=0), name="nomina_aplic_mov_monto_positivo_ck"
            ),
        ]


class HistorialPagoNomina(models.Model):
    pago = models.ForeignKey(PagoNomina, on_delete=models.PROTECT, related_name="historial")
    evento = models.CharField(max_length=30)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    motivo = models.TextField(blank=True)
    datos = models.JSONField(default=dict)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ("view",)
        ordering = ("fecha", "pk")


class RemesaNomina(Base):
    """Aplicación a un único crédito del devengo; no reduce el neto del empleado."""
    obligacion = models.ForeignKey(ObligacionPagoNomina, on_delete=models.PROTECT, related_name="remesas")
    linea = models.ForeignKey("contabilidad.LineaAsientoContable", on_delete=models.PROTECT, related_name="remesas")
    concepto = models.CharField(max_length=24)
    acreedor = models.ForeignKey("compras.Proveedor", on_delete=models.PROTECT)
    cuenta = models.ForeignKey("tesoreria.CuentaBancariaEmpresa", on_delete=models.PROTECT)
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    fecha = models.DateField()
    referencia = models.CharField(max_length=80)
    clave = models.UUIDField()
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    egreso = models.OneToOneField("tesoreria.MovimientoTesoreria", on_delete=models.PROTECT, null=True,
                                  related_name="remesa_nomina")
    asiento = models.OneToOneField("contabilidad.AsientoContable", on_delete=models.PROTECT, null=True,
                                   related_name="remesa_nomina")
    retorno = models.OneToOneField("tesoreria.MovimientoTesoreria", on_delete=models.PROTECT, null=True,
                                   related_name="retorno_nomina")
    contrapartida = models.OneToOneField("contabilidad.AsientoContable", on_delete=models.PROTECT,
                                        null=True, related_name="reverso_remesa")
    revertida_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                     related_name="+", null=True)
    revertida_en = models.DateTimeField(null=True)
    motivo = models.CharField(max_length=200, blank=True)
    comprobante = models.BinaryField(editable=False, default=bytes)
    sha256 = models.CharField(max_length=64, editable=False)

    class Meta:
        default_permissions = ("view",)
        permissions = [
            ("registrar_remesa", "Remitir pasivos de nómina a terceros"),
            ("revertir_remesa", "Revertir remesa de nómina documentada"),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(monto__gt=0), name="nom_remesa_positiva"),
            models.UniqueConstraint(fields=("empresa", "clave"), name="nom_remesa_clave"),
            models.UniqueConstraint(fields=("empresa", "cuenta", "referencia"), name="nom_remesa_ref"),
            models.CheckConstraint(
                condition=(
                    models.Q(contrapartida=None, retorno=None, revertida_en=None, revertida_por=None)
                    | models.Q(contrapartida__isnull=False, retorno__isnull=False,
                               revertida_en__isnull=False, revertida_por__isnull=False)
                ), name="nom_remesa_retorno_integro",
            ),
        ]


class HistorialNomina(models.Model):
    nomina = models.ForeignKey(Nomina, on_delete=models.CASCADE, related_name="historial")
    estado_anterior = models.CharField(max_length=15)
    estado_nuevo = models.CharField(max_length=15)
    fecha = models.DateTimeField(auto_now_add=True)


class CobroCapital(Base):
    prestamo = models.ForeignKey(PrestamoEmpleado, on_delete=models.PROTECT, related_name="abonos_banco")
    cuenta = models.ForeignKey("tesoreria.CuentaBancariaEmpresa", on_delete=models.PROTECT)
    fecha = models.DateField()
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    referencia = models.CharField(max_length=80)
    clave = models.UUIDField()
    distribucion = models.JSONField()
    movimiento = models.OneToOneField("tesoreria.MovimientoTesoreria", on_delete=models.PROTECT, null=True)
    asiento = models.OneToOneField("contabilidad.AsientoContable", on_delete=models.PROTECT, null=True)
    recibo = models.BinaryField(editable=False)
    sha256 = models.CharField(max_length=64)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    contrapartida = models.OneToOneField("contabilidad.AsientoContable", on_delete=models.PROTECT,
                                         related_name="+", null=True)
    salida = models.OneToOneField("tesoreria.MovimientoTesoreria", on_delete=models.PROTECT, related_name="+", null=True)
    revertido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    motivo = models.CharField(max_length=200, blank=True)
    revertido_en = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("empresa", "cuenta", "referencia"), name="nom_capital_ref_uniq"),
            models.UniqueConstraint(fields=("empresa", "clave"), name="nom_capital_op_uniq"),
            models.CheckConstraint(condition=models.Q(monto__gt=0), name="nom_capital_pos_ck"),
        ]


class ReversionDevengo(Base):
    nomina = models.OneToOneField(Nomina, on_delete=models.PROTECT, related_name="anulacion_devengo")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    motivo = models.CharField(max_length=200)
    soporte = models.CharField(max_length=96)
    enlaces = models.JSONField()


class PoliticaReingreso(Base):
    # Un acto escrito por tramo. No recalcula antigüedad, prestaciones ni derechos de otras relaciones.
    episodio = models.OneToOneField("rrhh.ReingresoEmpleado", on_delete=models.PROTECT, related_name="control_nomina")
    contrato = models.OneToOneField("rrhh.ContratoEmpleado", on_delete=models.PROTECT)
    inicio = models.DateField()
    salida_anterior = models.DateField()
    salario = models.DecimalField(max_digits=18, decimal_places=2)
    nativos_previos = models.JSONField()
    soporte = models.CharField(max_length=96)
    continuidad = models.CharField(max_length=18)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)


class EvidenciaFiscalNomina(Base):
    """Hecho fechado e inmutable; no sobrescribe vigencias ni declaraciones previas."""
    empleado = models.ForeignKey("rrhh.Empleado", on_delete=models.PROTECT)
    obligacion = models.ForeignKey(ObligacionPagoNomina, on_delete=models.PROTECT, null=True, related_name="constancias_fiscales")
    periodo = models.CharField(max_length=7)
    clase = models.CharField(max_length=24)
    referencia = models.CharField(max_length=96)
    huella = models.CharField(max_length=64)
    datos = models.JSONField()
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    asiento = models.ForeignKey("contabilidad.AsientoContable", on_delete=models.PROTECT, null=True, related_name="+")
    anterior = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="rectificaciones")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("empresa", "clase", "referencia"), name="nomina_fiscal_sustento_uniq"),
            models.UniqueConstraint(fields=("obligacion",), condition=models.Q(clase="NAVIDAD"),
                                    name="nomina_navidad_hecho_uniq"),
            models.UniqueConstraint(fields=("obligacion",), condition=models.Q(clase="ATRASO"),
                                    name="nomina_atraso_fiscal_uniq"),
            models.UniqueConstraint(fields=("anterior",), condition=models.Q(anterior__isnull=False),
                                    name="nomina_corrige_una_vez_uniq"),
        ]
