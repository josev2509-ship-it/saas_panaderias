"""No inventar soporte bancario para los depósitos previos al nuevo libro de factoring."""
from django.db import migrations, models
from django.db.models import F
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone


def separar_fecha_tecnica(apps, schema_editor):
    alias = schema_editor.connection.alias
    registro = MigrationRecorder(schema_editor.connection).migration_qs
    try:
        aplicada = registro.get(
            app="comercial", name="0017_cesionfactoring_base_anticipo_and_more"
        ).applied
    except registro.model.DoesNotExist as exc:
        raise RuntimeError("No se identifica el inicio del historial de fechas de factoring.") from exc
    # 0017 da a los preexistentes la fecha local del DDL, sin actor, clave ni
    # referencia. No usar la fecha de registro como sustituto de la efectiva.
    dia = (timezone.localtime(aplicada, timezone.get_default_timezone()).date()
           if timezone.is_aware(aplicada) else aplicada.date())
    movimientos = apps.get_model("comercial", "MovimientoFactoring").objects.using(alias)
    candidatos = movimientos.filter(
        fecha__lt=aplicada, fecha_efectiva=dia, fecha_tecnica_0017__isnull=True,
        clave_idempotencia="", hash_solicitud="", creado_por__isnull=True,
        referencia="", observaciones="", moneda__isnull=True, medio="",
        recibo_cobro__isnull=True, reverso_de__isnull=True,
        monto_anticipo=0, monto_remanente=0, monto_reserva=0,
        monto_no_aplicado=0, aplicado_cxc=0,
    )
    candidatos.update(fecha_tecnica_0017=F("fecha_efectiva"), fecha_efectiva=None)


def reponer_valor_anterior(apps, schema_editor):
    """Solo devuelve la representación previa cuando no se perdería una fecha nueva."""
    movimientos = apps.get_model("comercial", "MovimientoFactoring").objects.using(
        schema_editor.connection.alias
    )
    archivados = movimientos.filter(fecha_tecnica_0017__isnull=False)
    if (archivados.filter(fecha_efectiva__isnull=False).exists()
            or movimientos.filter(fecha_tecnica_0017__isnull=True, fecha_efectiva__isnull=True).exists()):
        raise RuntimeError("El esquema anterior no conserva la evidencia de fechas. No revertir.")
    archivados.update(fecha_efectiva=F("fecha_tecnica_0017"))


class Migration(migrations.Migration):
    dependencies = [("comercial", "0022_entidad_factoring")]

    operations = [
        migrations.AddField(
            model_name="movimientofactoring", name="fecha_tecnica_0017",
            field=models.DateField(blank=True, editable=False, null=True),
        ),
        migrations.AlterField(
            model_name="movimientofactoring", name="fecha_efectiva",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(separar_fecha_tecnica, reponer_valor_anterior),
    ]
