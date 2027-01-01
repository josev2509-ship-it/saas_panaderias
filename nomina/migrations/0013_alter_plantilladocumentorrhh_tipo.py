# Gestión Humana: cambios aditivos. Sin emisión ni reconstrucción histórica.
from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [
        ('nomina', '0012_circuitos'),
    ]
    operations = [
        migrations.AlterField(
            model_name='plantilladocumentorrhh',
            name='tipo',
            field=models.CharField(choices=[('VOLANTE', 'Volante de pago'), ('NOMINA', 'Resumen de nómina'), ('PRESTACIONES', 'Cálculo de prestaciones'), ('LIQUIDACION', 'Carta de liquidación'), ('LABORAL', 'Carta laboral'), ('CONSULAR', 'Carta consular'), ('BANCARIA', 'Carta bancaria'), ('CONTRATO', 'Contrato por tiempo indefinido (fijo)'), ('ANEXO', 'Anexo de funciones'), ('TEMPORAL', 'Contrato por cierto tiempo (temporal)'), ('EXPEDIENTE', 'Ficha privada'), ('REGALIA', 'Salario de Navidad'), ('CAPACITACION', 'Constancia de capacitación'), ('VACACIONES', 'Constancia de vacaciones aprobadas'), ('LICENCIA', 'Constancia de permiso o licencia aprobado')], max_length=20),
        ),
    ]
