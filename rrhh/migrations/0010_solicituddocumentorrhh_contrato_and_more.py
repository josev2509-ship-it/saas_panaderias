# Gestión Humana: cambios aditivos. Sin emisión ni reconstrucción histórica.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [
        ('conduces', '0049_roles_empresariales'),
        ('documentos', '0001_initial'),
        ('rrhh', '0009_puesto_activo_puesto_rrhh_puesto_empresa_codigo_uniq'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.AddField(
            model_name='solicituddocumentorrhh',
            name='contrato',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='rrhh.contratoempleado'),
        ),
        migrations.AddField(
            model_name='solicituddocumentorrhh',
            name='documento',
            field=models.OneToOneField(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='emision_gh', to='documentos.documento'),
        ),
        migrations.AddField(
            model_name='solicituddocumentorrhh',
            name='emitido_en',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='solicituddocumentorrhh',
            name='emitido_por',
            field=models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='solicituddocumentorrhh',
            name='preparacion',
            field=models.JSONField(blank=True, default=dict, editable=False),
        ),
        migrations.AlterField(
            model_name='solicituddocumentorrhh',
            name='tipo',
            field=models.CharField(choices=[('LABORAL', 'Certificación laboral'), ('BANCARIA', 'Carta bancaria'), ('CONSULAR', 'Carta consular'), ('CONTRATO', 'Contrato por tiempo indefinido (fijo)'), ('TEMPORAL', 'Contrato por cierto tiempo (temporal)'), ('ANEXO', 'Anexo de funciones'), ('EXPEDIENTE', 'Expediente del empleado'), ('LIQUIDACION', 'Carta de cálculo o liquidación'), ('REGALIA', 'Salario de Navidad'), ('CAPACITACION', 'Constancia de capacitación'), ('VACACIONES', 'Constancia de vacaciones aprobadas'), ('LICENCIA', 'Constancia de permiso o licencia aprobado')], max_length=20),
        ),
        migrations.CreateModel(
            name='ConfiguracionDocumentalGH',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('cargo', models.CharField(blank=True, max_length=120, verbose_name='Cargo del encargado de Gestión Humana')),
                ('empresa', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, to='conduces.empresa')),
                ('encargado', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='rrhh.empleado')),
            ],
        ),
    ]
