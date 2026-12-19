import os
from io import StringIO

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "panaderia_saas.settings")

import django

django.setup()

from django.contrib.auth.models import User
from django.core.management import call_command
from django.utils import timezone

from comercial.models import CuentaPorCobrar
from conduces.models import ComprobanteFiscal, Empresa, Factura


user = User.objects.create_superuser("ci-reconcile", "ci-reconcile@example.invalid", "x")
empresa = Empresa.objects.create(usuario=user, nombre="Conciliación sintética")
comprobante = ComprobanteFiscal.objects.create(
    empresa=empresa,
    tipo="B15",
    ncf="B1500999999",
    fecha_validez=timezone.localdate(),
    usado=True,
)
Factura.objects.create(
    empresa=empresa,
    comprobante=comprobante,
    cliente_nombre="Cliente histórico sintético",
    cliente_rnc="101000001",
    fecha_factura=timezone.localdate(),
    fecha_inicio=timezone.localdate(),
    fecha_fin=timezone.localdate(),
    total="125.00",
    estado="emitida",
)
antes = CuentaPorCobrar.objects.filter(empresa=empresa).count()
salida = StringIO()
call_command("conciliar_facturas_historicas_cxc", empresa=empresa.pk, stdout=salida)
despues = CuentaPorCobrar.objects.filter(empresa=empresa).count()
assert antes == despues == 0
assert "No se modificaron datos" in salida.getvalue()
print("HISTORICAL_RECONCILIATION_READ_ONLY=OK")
