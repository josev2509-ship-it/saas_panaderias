import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "panaderia_saas.settings")

import django

django.setup()

from django.contrib.auth.models import User
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.o2c_full import solicitar_factoring
from comercial.models import Cliente, CuentaPorCobrar, FacturaVenta, NotaCreditoVenta, NotaDebitoVenta
from conduces.models import Empresa
from core.application.operation_context import OperationContext


user = User.objects.create_superuser("ci-ui", "ci-ui@example.invalid", "ci-ui-password")
empresa = Empresa.objects.create(usuario=user, nombre="SASTRE CI Visual")
moneda = Moneda.objects.create(codigo="VIS", nombre="Peso visual", simbolo="RD$")
moneda_empresa = MonedaEmpresa.objects.create(empresa=empresa, moneda=moneda, es_base=True)
cliente = Cliente.objects.create(
    empresa=empresa,
    codigo="CI-VIS",
    tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
    nombre_comercial="Cliente demostración CI",
    rnc_cedula="101000001",
    condicion_pago=Cliente.CondicionPago.CREDITO,
    moneda_comercial=moneda_empresa,
    creado_por=user,
)
factura = FacturaVenta.objects.create(
    empresa=empresa,
    numero="CI-FAC-0001",
    cliente=cliente,
    moneda=moneda_empresa,
    fecha=timezone.localdate(),
    vence_el=timezone.localdate(),
    estado="EMITIDA",
    ncf="B0100000001",
    subtotal=1000,
    total=1000,
    creado_por=user,
)
cuenta = CuentaPorCobrar.objects.create(
    empresa=empresa,
    factura=factura,
    cliente=cliente,
    moneda=moneda_empresa,
    fecha_emision=timezone.localdate(),
    fecha_vencimiento=timezone.localdate(),
    monto_original=1000,
    saldo=1000,
    creado_por=user,
)
NotaCreditoVenta.objects.create(empresa=empresa, numero="CI-NC-1", factura=factura, moneda=moneda_empresa, motivo="Ajuste sintético", comprobante="B04", estado="EMITIDA", total=100, creado_por=user)
NotaDebitoVenta.objects.create(empresa=empresa, numero="CI-ND-1", factura=factura, moneda=moneda_empresa, motivo="Ajuste sintético", comprobante="B03", estado="EMITIDA", total=25, creado_por=user)
solicitar_factoring(context=OperationContext(empresa=empresa, usuario=user, clave_idempotente="ci-ui-factor"), cuenta_id=cuenta.pk, factor="Factor CI", monto=500, porcentaje=80)
print(f"UI_FIXTURE factura={factura.pk} cuenta={cuenta.pk}")
