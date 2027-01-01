import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('compras', '0007_inabie_order_draft'),
        ('conduces', '0049_roles_empresariales'),
        ('contabilidad', '0019_convergencia_solicitudpago_umpi'),
        ('nomina', '0010_recibonomina_contenido_hash_and_more'),
        ('tesoreria', '0002_importacionextractobancario_lineaextractobancario_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='RemesaNomina',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('creado_en', models.DateTimeField(auto_now_add=True)),
                ('concepto', models.CharField(max_length=24)),
                ('monto', models.DecimalField(decimal_places=2, max_digits=18)),
                ('fecha', models.DateField()),
                ('referencia', models.CharField(max_length=80)),
                ('clave', models.UUIDField()),
                ('revertida_en', models.DateTimeField(null=True)),
                ('motivo', models.CharField(blank=True, max_length=200)),
                ('comprobante', models.BinaryField(default=bytes)),
                ('sha256', models.CharField(editable=False, max_length=64)),
                ('acreedor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='compras.proveedor')),
                ('asiento', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='remesa_nomina', to='contabilidad.asientocontable')),
                ('contrapartida', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='reverso_remesa', to='contabilidad.asientocontable')),
                ('cuenta', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='tesoreria.cuentabancariaempresa')),
                ('egreso', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='remesa_nomina', to='tesoreria.movimientotesoreria')),
                ('empresa', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='conduces.empresa')),
                ('linea', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='remesas', to='contabilidad.lineaasientocontable')),
                ('obligacion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='remesas', to='nomina.obligacionpagonomina')),
                ('retorno', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='retorno_nomina', to='tesoreria.movimientotesoreria')),
                ('revertida_por', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('usuario', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'permissions': [('registrar_remesa', 'Remitir pasivos de nómina a terceros'), ('revertir_remesa', 'Revertir remesa de nómina documentada')],
                'default_permissions': ('view',),
                'constraints': [models.CheckConstraint(condition=models.Q(('monto__gt', 0)), name='nom_remesa_positiva'), models.UniqueConstraint(fields=('empresa', 'clave'), name='nom_remesa_clave'), models.UniqueConstraint(fields=('empresa', 'cuenta', 'referencia'), name='nom_remesa_ref'), models.CheckConstraint(condition=models.Q(models.Q(('contrapartida', None), ('retorno', None), ('revertida_en', None), ('revertida_por', None)), models.Q(('contrapartida__isnull', False), ('retorno__isnull', False), ('revertida_en__isnull', False), ('revertida_por__isnull', False)), _connector='OR'), name='nom_remesa_retorno_integro')],
            },
        ),
    ]
