from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.contrib.auth.models import User
from django.db import connections
from django.test import TransactionTestCase
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.o2c_full import aplicar_cobro, registrar_cobro, solicitar_factoring
from comercial.models import CesionFactoring, Cliente, CuentaPorCobrar, FacturaVenta
from conduces.models import Empresa
from core.application.operation_context import OperationContext


class FinancialPostgreSQLConcurrencyTest(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.assertEqual(connections["default"].vendor, "postgresql")
        self.user = User.objects.create_superuser("pg-fin", "pg-fin@example.invalid", "x")
        self.empresa = Empresa.objects.create(usuario=self.user, nombre="Finanzas PostgreSQL")
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        self.moneda = MonedaEmpresa.objects.create(empresa=self.empresa, moneda=moneda, es_base=True)
        self.cliente = Cliente.objects.create(
            empresa=self.empresa,
            codigo="PG-FIN",
            tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente sintético",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=self.moneda,
            creado_por=self.user,
        )
        factura = FacturaVenta.objects.create(
            empresa=self.empresa,
            numero="PG-F-1",
            cliente=self.cliente,
            moneda=self.moneda,
            fecha=timezone.localdate(),
            vence_el=timezone.localdate(),
            estado="EMITIDA",
            subtotal=100,
            total=100,
            creado_por=self.user,
        )
        self.cuenta = CuentaPorCobrar.objects.create(
            empresa=self.empresa,
            factura=factura,
            cliente=self.cliente,
            moneda=self.moneda,
            fecha_emision=timezone.localdate(),
            fecha_vencimiento=timezone.localdate(),
            monto_original=100,
            saldo=100,
            creado_por=self.user,
        )

    def _parallel(self, callback):
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                return callback(index)
            except Exception as exc:  # el resultado concurrente puede ser un rechazo de negocio/BD
                return exc
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(run, range(2)))

    def test_cobros_concurrentes_no_sobreaplican_la_cuenta(self):
        recibos = [
            registrar_cobro(
                context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente=f"recibo-{i}"),
                cliente=self.cliente,
                moneda=self.moneda,
                monto=Decimal("75"),
                metodo="TRANSFERENCIA",
            )
            for i in range(2)
        ]

        def aplicar(index):
            return aplicar_cobro(
                context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente=f"aplicar-{index}"),
                recibo_id=recibos[index].pk,
                cuenta_id=self.cuenta.pk,
                monto=Decimal("75"),
            ).pk

        resultados = self._parallel(aplicar)
        self.cuenta.refresh_from_db()
        self.assertEqual(self.cuenta.saldo, Decimal("25"))
        self.assertEqual(sum(not isinstance(r, Exception) for r in resultados), 1)

    def test_factoring_concurrente_crea_una_sola_cesion(self):
        def solicitar(index):
            return solicitar_factoring(
                context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente=f"factor-{index}"),
                cuenta_id=self.cuenta.pk,
                factor="Factor sintético",
                porcentaje=Decimal("80"),
            ).pk

        resultados = self._parallel(solicitar)
        self.assertEqual(CesionFactoring.objects.filter(cuenta=self.cuenta).count(), 1)
        self.assertEqual(sum(not isinstance(r, Exception) for r in resultados), 1)
