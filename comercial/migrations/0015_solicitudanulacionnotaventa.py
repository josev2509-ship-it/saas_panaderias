import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("comercial", "0014_notacreditoventa_clave_idempotencia_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SolicitudAnulacionNotaVenta",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("creado_en", models.DateTimeField(auto_now_add=True)),
                ("actualizado_en", models.DateTimeField(auto_now=True)),
                ("tipo_nota", models.CharField(choices=[("CREDITO", "Crédito"), ("DEBITO", "Débito")], max_length=10)),
                ("estado", models.CharField(choices=[("SOLICITADA", "Solicitada"), ("AUTORIZADA", "Autorizada"), ("RECHAZADA", "Rechazada"), ("EJECUTADA", "Ejecutada")], default="SOLICITADA", max_length=12)),
                ("estado_fiscal", models.CharField(choices=[("NO_APLICA", "No aplica"), ("PENDIENTE_GESTION_FISCAL", "Pendiente de gestión fiscal"), ("GESTION_FISCAL_CONFIRMADA", "Gestión fiscal confirmada")], default="NO_APLICA", max_length=30)),
                ("motivo", models.TextField()),
                ("clave_idempotencia", models.CharField(max_length=64)),
                ("solicitado_en", models.DateTimeField(auto_now_add=True)),
                ("autorizado_en", models.DateTimeField(blank=True, null=True)),
                ("ejecutado_en", models.DateTimeField(blank=True, null=True)),
                ("asiento_reversion_id", models.PositiveBigIntegerField(blank=True, null=True)),
                ("autorizado_por", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="autorizaciones_anulacion_notas", to=settings.AUTH_USER_MODEL)),
                ("creado_por", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("ejecutado_por", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="ejecuciones_anulacion_notas", to=settings.AUTH_USER_MODEL)),
                ("empresa", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="conduces.empresa")),
                ("nota_credito", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="solicitudes_anulacion", to="comercial.notacreditoventa")),
                ("nota_debito", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="solicitudes_anulacion", to="comercial.notadebitoventa")),
                ("solicitado_por", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="solicitudes_anulacion_notas", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "permissions": [("solicitar_anulacion_nota", "Puede solicitar la anulación de notas de venta"), ("autorizar_anulacion_nota", "Puede autorizar la anulación de notas de venta"), ("ejecutar_anulacion_nota", "Puede ejecutar la anulación de notas de venta")],
                "constraints": [
                    models.CheckConstraint(condition=models.Q(models.Q(("nota_credito__isnull", False), ("nota_debito__isnull", True), ("tipo_nota", "CREDITO")), models.Q(("nota_credito__isnull", True), ("nota_debito__isnull", False), ("tipo_nota", "DEBITO")), _connector="OR"), name="o2c_solanu_nota_tipo_ck"),
                    models.UniqueConstraint(fields=("empresa", "clave_idempotencia"), name="o2c_solanu_emp_idem_uniq"),
                ],
            },
        ),
    ]
