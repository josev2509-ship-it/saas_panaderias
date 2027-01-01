from datetime import date
from decimal import Decimal

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from conduces.models import Empresa


class PayrollBiweeklyMigrationTests(TransactionTestCase):
    """La extensión 0006 debe ser aditiva y conservar la nómina histórica."""

    migrate_from = ("nomina", "0005_cuotaprestamoempleado_estado_and_more")
    migrate_to = (
        "nomina",
        "0006_incidenciacalculonomina_referenciasalariociclo_and_more",
    )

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

        company = Empresa.objects.create(nombre="Histórico migración 07-A")
        payroll_type = TipoNomina.objects.create(
            empresa_id=company.pk,
            nombre="Histórica mensual",
            periodicidad="MENSUAL",
        )
        period = PeriodoNomina.objects.create(
            empresa_id=company.pk,
            tipo_id=payroll_type.pk,
            desde=date(2026, 7, 1),
            hasta=date(2026, 7, 31),
            estado="CERRADO",
        )
        payroll = Nomina.objects.create(
            empresa_id=company.pk,
            periodo_id=period.pk,
            numero="NOM-HIST-0001",
            estado="CERRADA",
            total_ingresos=Decimal("30000.01"),
            total_deducciones=Decimal("2500.00"),
            total_neto=Decimal("27500.01"),
        )
        self.period_id = period.pk
        self.payroll_id = payroll.pk

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        self.apps = executor.loader.project_state([self.migrate_to]).apps

    @staticmethod
    def _restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_historical_period_and_payroll_are_preserved_without_invented_calendar(self):
        PeriodoNomina = self.apps.get_model("nomina", "PeriodoNomina")
        Nomina = self.apps.get_model("nomina", "Nomina")

        period = PeriodoNomina.objects.get(pk=self.period_id)
        payroll = Nomina.objects.get(pk=self.payroll_id)

        self.assertIsNone(period.ciclo)
        self.assertIsNone(period.quincena)
        self.assertIsNone(period.corte_novedades)
        self.assertIsNone(period.fecha_pago_prevista)
        self.assertEqual(period.calendario_version, "")
        self.assertEqual(payroll.total_neto, Decimal("27500.01"))
        self.assertEqual(payroll.estado, "CERRADA")
        self.assertFalse(payroll.requiere_revision)
