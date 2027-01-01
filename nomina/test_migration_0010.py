from datetime import date
from decimal import Decimal

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from conduces.models import Empresa


class PayrollPaymentsMigrationTests(TransactionTestCase):
    """0010 is additive and must not invent payment evidence for legacy states."""

    migrate_from = ("nomina", "0009_cuotaprestamoempleado_periodo_clave_and_more")
    migrate_to = ("nomina", "0010_recibonomina_contenido_hash_and_more")

    def setUp(self):
        super().setUp()
        # Reponer el esquema vigente también cuando falle una aserción histórica.
        self.addCleanup(self._restore_schema)
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        TipoNomina = old_apps.get_model("nomina", "TipoNomina")
        PeriodoNomina = old_apps.get_model("nomina", "PeriodoNomina")
        Nomina = old_apps.get_model("nomina", "Nomina")
        company = Empresa.objects.create(nombre="Histórico pagos nómina")
        payroll_type = TipoNomina.objects.create(
            empresa_id=company.pk, nombre="Mensual histórica", periodicidad="MENSUAL"
        )
        period = PeriodoNomina.objects.create(
            empresa_id=company.pk, tipo_id=payroll_type.pk,
            desde=date(2026, 11, 1), hasta=date(2026, 11, 30), estado="CERRADO",
        )
        payroll = Nomina.objects.create(
            empresa_id=company.pk, periodo_id=period.pk, numero="NOM-HIST-PAGADA",
            estado="PAGADA", total_ingresos=Decimal("10000.00"),
            total_deducciones=Decimal("1000.00"), total_neto=Decimal("9000.00"),
        )
        self.payroll_id = payroll.pk
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        self.apps = executor.loader.project_state([self.migrate_to]).apps

    @staticmethod
    def _restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_legacy_paid_payroll_is_preserved_without_invented_payments(self):
        Nomina = self.apps.get_model("nomina", "Nomina")
        Obligation = self.apps.get_model("nomina", "ObligacionPagoNomina")
        Payment = self.apps.get_model("nomina", "PagoNomina")
        payroll = Nomina.objects.get(pk=self.payroll_id)
        self.assertEqual(payroll.estado, "PAGADA")
        self.assertEqual(payroll.total_neto, Decimal("9000.00"))
        self.assertFalse(Obligation.objects.exists())
        self.assertFalse(Payment.objects.exists())
