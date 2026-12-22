from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from conduces.models import Empresa
from core.application.operation_context import OperationContext
from rrhh.models import CentroTrabajo, Departamento, Empleado, Puesto
from tesoreria.models import CuentaBancariaEmpresa, MovimientoTesoreria

from .models import ObligacionPagoNomina, PagoNomina, RegaliaPascual
from .payment_services import register_payment


class PayrollPaymentsPostgreSQLConcurrencyTests(TransactionTestCase):
    """Real row-lock tests. They intentionally skip on SQLite."""

    reset_sequences = True

    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("Requiere PostgreSQL real para validar select_for_update.")
        self.user = User.objects.create_superuser("pay-pg", "pay-pg@example.test", "test")
        self.company = Empresa.objects.create(
            usuario=self.user, nombre="Pago PG aislado", rnc="101077771", modulo_nomina=True
        )
        department = Departamento.objects.create(empresa=self.company, codigo="PG", nombre="PG")
        position = Puesto.objects.create(empresa=self.company, codigo="PG", nombre="PG")
        center = CentroTrabajo.objects.create(empresa=self.company, codigo="PG", nombre="PG")
        employee = Empleado.objects.create(
            empresa=self.company, codigo="EMP-PG", nombres="Prueba", apellidos="PG",
            identificacion="00100000777", puesto=position, departamento=department, centro=center,
            fecha_ingreso=date(2024, 1, 1), salario=Decimal("1000.00"),
        )
        currency = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        self.currency = MonedaEmpresa.objects.create(
            empresa=self.company, moneda=currency, activa=True, es_base=True
        )
        self.bank = CuentaBancariaEmpresa.objects.create(
            empresa=self.company, banco="Banco PG", numero_enmascarado="***PG",
            moneda=self.currency, saldo=Decimal("10000.00"), activa=True,
        )
        regalia = RegaliaPascual.objects.create(
            empresa=self.company, empleado=employee, anio=2026, monto=Decimal("1000.00"),
            estado="PENDIENTE_PAGO", total_base=Decimal("12000.00"),
            duodecima=Decimal("1000.00"), total_reconocido=Decimal("1000.00"),
            aprobado_por=self.user, aprobado_en=timezone.now(),
        )
        self.obligation = ObligacionPagoNomina.objects.create(
            empresa=self.company, empleado=employee, origen_tipo="REGALIA", regalia=regalia,
            moneda=self.currency, importe_reconocido=Decimal("1000.00"),
            reconocida_por=self.user, reconocida_en=timezone.now(), snapshot={"origen": "REGALIA"},
        )

    def _parallel(self, callback):
        from threading import Barrier
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                return callback(index)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run, index) for index in range(2)]
            results = []
            for future in futures:
                try:
                    results.append(("ok", future.result()))
                except Exception as exc:  # assertions inspect the concrete concurrent outcome
                    results.append(("error", exc))
            return results

    def _pay(self, index, *, amount, key):
        company = Empresa.objects.get(pk=self.company.pk)
        user = User.objects.get(pk=self.user.pk)
        obligation = ObligacionPagoNomina.objects.get(pk=self.obligation.pk)
        bank = CuentaBancariaEmpresa.objects.get(pk=self.bank.pk)
        return register_payment(
            context=OperationContext(empresa=company, usuario=user, origen="postgresql-test"),
            obligation=obligation, amount=amount, date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key=key(index), account=bank,
        ).pk

    @patch("nomina.payment_services.contabilizar_pago_nomina", return_value=SimpleNamespace(asiento_id=None))
    def test_concurrent_payments_cannot_overpay_the_obligation(self, _accounting):
        results = self._parallel(lambda index: self._pay(index, amount="600", key=lambda value: f"overpay-{value}"))
        self.assertEqual(sum(kind == "ok" for kind, _ in results), 1)
        self.assertEqual(sum(isinstance(value, ValidationError) for kind, value in results if kind == "error"), 1)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.importe_pagado, Decimal("600.00"))

    @patch("nomina.payment_services.contabilizar_pago_nomina", return_value=SimpleNamespace(asiento_id=None))
    def test_concurrent_same_idempotency_key_creates_one_payment(self, _accounting):
        results = self._parallel(lambda index: self._pay(index, amount="400", key=lambda value: "same-key"))
        self.assertEqual(sum(kind == "ok" for kind, _ in results), 2)
        self.assertEqual(len({value for kind, value in results if kind == "ok"}), 1)
        self.assertEqual(PagoNomina.objects.filter(empresa=self.company).count(), 1)
        self.assertEqual(MovimientoTesoreria.objects.filter(empresa=self.company).count(), 1)

    @patch("nomina.payment_services.contabilizar_pago_nomina", side_effect=RuntimeError("fallo contable sintético"))
    def test_accounting_failure_rolls_back_payment_movement_and_balance(self, _accounting):
        with self.assertRaisesMessage(RuntimeError, "fallo contable sintético"):
            self._pay(0, amount="400", key=lambda value: "rollback-key")
        self.bank.refresh_from_db()
        self.obligation.refresh_from_db()
        self.assertEqual(self.bank.saldo, Decimal("10000.00"))
        self.assertEqual(self.obligation.importe_pagado, Decimal("0.00"))
        self.assertFalse(PagoNomina.objects.exists())
        self.assertFalse(MovimientoTesoreria.objects.exists())
