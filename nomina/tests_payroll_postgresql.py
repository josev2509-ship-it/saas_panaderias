from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from unittest import SkipTest

from django.contrib.auth.models import User
from django.db import connection, connections
from django.test import TransactionTestCase

from conduces.models import Empresa
from rrhh.models import CentroTrabajo, Departamento, Empleado, Puesto

from .models import PeriodoNomina, ReferenciaSalarioCiclo, TipoNomina
from .payroll_engine import _canonical_concepts, ensure_legal_parameters, process_payroll


class BiweeklyPayrollPostgreSQLConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connection.vendor != "postgresql":
            raise SkipTest("Requiere una base PostgreSQL aislada.")

    def setUp(self):
        user = User.objects.create_user("payroll-pg")
        self.company = Empresa.objects.create(usuario=user, nombre="Payroll PG", modulo_nomina=True)
        department = Departamento.objects.create(empresa=self.company, codigo="ADM", nombre="Administración")
        position = Puesto.objects.create(empresa=self.company, codigo="ANA", nombre="Analista")
        center = CentroTrabajo.objects.create(empresa=self.company, codigo="SDQ", nombre="Principal")
        self.employee = Empleado.objects.create(
            empresa=self.company,
            codigo="PG-001",
            nombres="Prueba",
            apellidos="PostgreSQL",
            identificacion="PG-001",
            puesto=position,
            departamento=department,
            centro=center,
            fecha_ingreso=date(2020, 1, 1),
            salario=Decimal("30000.01"),
            frecuencia_salario="MENSUAL",
            frecuencia_pago="QUINCENAL",
            estado="ACTIVO",
        )
        kind = TipoNomina.objects.create(empresa=self.company, nombre="Quincenal", periodicidad="QUINCENAL")
        self.periods = []
        for fortnight, start, end in (
            (1, date(2026, 8, 1), date(2026, 8, 15)),
            (2, date(2026, 8, 16), date(2026, 8, 31)),
        ):
            period = PeriodoNomina.objects.create(
                empresa=self.company,
                tipo=kind,
                desde=start,
                hasta=end,
                ciclo=date(2026, 8, 1),
                quincena=fortnight,
                corte_novedades=end,
                fecha_pago_prevista=end,
                calendario_version="PG-SINTETICO-V1",
            )
            period.empleados.add(self.employee)
            self.periods.append(period)
        ensure_legal_parameters(self.company, date(2026, 8, 31))
        _canonical_concepts(self.company)

    def test_q1_y_q2_concurrentes_share_one_salary_reference(self):
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                payroll = process_payroll(empresa=self.company, periodo=self.periods[index])
                return payroll.detalles.get().salario_periodo
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            amounts = list(executor.map(run, (0, 1)))
        self.assertEqual(sum(amounts, Decimal("0")), Decimal("30000.01"))
        self.assertEqual(
            ReferenciaSalarioCiclo.objects.filter(
                empresa=self.company, empleado=self.employee, ciclo=date(2026, 8, 1)
            ).count(),
            1,
        )
