"""El estado PENDIENTE_APROBACION del servicio existente no cabe en varchar(15)."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("contabilidad", "0017_solicitudpago_programacion")]
    operations = [
        migrations.AlterField(
            model_name="solicitudpago",
            name="estado",
            field=models.CharField(default="BORRADOR", max_length=24),
        ),
    ]
