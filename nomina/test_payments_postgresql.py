from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from contabilidad.api import contabilizar, contabilizar_pago_nomina
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from conduces.models import Empresa
from contabilidad.models import AsientoContable, DiarioContable, PeriodoContable, CuentaContable, PlanCuenta, ReglaContabilizacion
from core.application.operation_context import OperationContext
from rrhh.models import CentroTrabajo, Departamento, Empleado, Puesto
from tesoreria.models import CuentaBancariaEmpresa, MovimientoTesoreria

from .models import ObligacionPagoNomina, PagoNomina, RegaliaPascual
from .payment_services import ensure_regalia_obligation, register_payment, reverse_payment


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

        self.plan = PlanCuenta.objects.create(
            empresa=self.company, codigo="PC", nombre="Plan CI", creado_por=self.user
        )
        accounts = (
            ("5101", "Gasto salarios", "GASTO", "DEBITO"),
            ("5102", "Gasto aportes", "GASTO", "DEBITO"),
            ("5103", "Gasto regalía", "GASTO", "DEBITO"),
            ("2101", "Neto por pagar", "PASIVO", "CREDITO"),
            ("2102", "Deducciones por pagar", "PASIVO", "CREDITO"),
            ("2103", "Aportes por pagar", "PASIVO", "CREDITO"),
            ("2104", "Regalía por pagar", "PASIVO", "CREDITO"),
            ("1101", "Banco", "ACTIVO", "DEBITO"),
            ("1102", "Préstamos empleados", "ACTIVO", "DEBITO"),
        )
        for code, name, kind, nature in accounts:
            CuentaContable.objects.create(
                empresa=self.company, plan=self.plan, codigo=code, nombre=name, tipo=kind,
                naturaleza=nature, creado_por=self.user,
            )
        self.period = PeriodoContable.objects.create(
            empresa=self.company, anio=2026, mes=12, fecha_inicio=date(2026, 12, 1),
            fecha_fin=date(2026, 12, 31), estado="ABIERTO", creado_por=self.user,
        )
        self.diary = DiarioContable.objects.create(
            empresa=self.company, codigo="GENERAL", nombre="General", activo=True,
            creado_por=self.user,
        )
        ReglaContabilizacion.objects.create(
            empresa=self.company, evento="REGALIA_RECONOCIMIENTO", version=1, activa=True,
            configuracion={"gasto_regalia": "5103", "pasivo_regalia": "2104"}, creado_por=self.user,
        )
        ReglaContabilizacion.objects.create(
            empresa=self.company, evento="PAGO_REGALIA", version=1, activa=True,
            configuracion={"debito": "2104", "credito": "1101"}, creado_por=self.user,
        )
        self._accrue(self.obligation)

    def _accrue(self, due):
        # Saldo de apertura explícito del ensayo de carrera, no una fecha de
        # aprobación inventada. El abono real exige pasivo previo desde el corte.
        contabilizar(
            context=OperationContext(empresa=self.company, usuario=self.user, origen="pg-test"),
            origen_tipo="PROVISION_REGALIA", origen_id=f"{due.empleado_id}:{due.regalia.anio}",
            concepto="Control de cobertura PG", fecha=date(2026, 12, 1), moneda=self.currency,
            lineas=[{"cuenta": CuentaContable.objects.get(plan=self.plan, codigo=code), side: due.importe_reconocido}
                    for code, side in (("5103", "debito"), ("2104", "credito"))],
        )
        due.provision_reconocida = due.importe_reconocido
        due.save(update_fields=("provision_reconocida",))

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

    @patch("nomina.payment_services.contabilizar_pago_nomina", wraps=contabilizar_pago_nomina)
    def test_concurrent_payments_cannot_overpay_the_obligation(self, _accounting):
        results = self._parallel(lambda index: self._pay(index, amount="600", key=lambda value: f"overpay-{value}"))
        self.assertEqual(sum(kind == "ok" for kind, _ in results), 1)
        self.assertEqual(sum(isinstance(value, ValidationError) for kind, value in results if kind == "error"), 1)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.importe_pagado, Decimal("600.00"))

    @patch("nomina.payment_services.contabilizar_pago_nomina", wraps=contabilizar_pago_nomina)
    def test_concurrent_same_idempotency_key_creates_one_payment(self, _accounting):
        results = self._parallel(lambda index: self._pay(index, amount="400", key=lambda value: "same-key"))
        self.assertEqual(sum(kind == "ok" for kind, _ in results), 2)
        self.assertEqual(len({value for kind, value in results if kind == "ok"}), 1)
        self.assertEqual(PagoNomina.objects.filter(empresa=self.company).count(), 1)
        self.assertEqual(MovimientoTesoreria.objects.filter(empresa=self.company).count(), 1)

    def test_same_bank_egress_cannot_be_exhausted_twice_by_two_obligations(self):
        movement = MovimientoTesoreria.objects.create(
            empresa=self.company, cuenta=self.bank, tipo="EGRESO", fecha=date(2026, 12, 20),
            monto=Decimal("900.00"), referencia="BANCO:LOTE-LOCAL",
        )
        period, diary = self.period, self.diary
        posted = AsientoContable.objects.create(
            empresa=self.company, numero="PG-EGRESO", periodo=period, diario=diary,
            fecha=movement.fecha, concepto="Lote sintético", moneda=self.currency,
            estado="CONTABILIZADO", origen_tipo="MOVIMIENTO_TESORERIA", origen_id=str(movement.pk),
            clave_idempotencia="pg-existing", total_debito=movement.monto, total_credito=movement.monto,
            creado_por=self.user,
        )
        from contabilidad.models import LineaAsientoContable
        for code, side in (("2104", "debito"), ("1101", "credito")):
            LineaAsientoContable.objects.create(
                asiento=posted, cuenta=CuentaContable.objects.get(plan=self.plan, codigo=code),
                **{side: movement.monto},
            )
        annual = RegaliaPascual.objects.create(
            empresa=self.company, empleado=self.obligation.empleado, anio=2025, monto=Decimal("1000.00"),
            estado="PENDIENTE_PAGO", total_reconocido=Decimal("1000.00"), aprobado_por=self.user,
            aprobado_en=timezone.now(),
        )
        other = ObligacionPagoNomina.objects.create(
            empresa=self.company, empleado=annual.empleado, origen_tipo="REGALIA", regalia=annual,
            moneda=self.currency, importe_reconocido=annual.monto,
            reconocida_por=self.user, reconocida_en=timezone.now(), snapshot={"origen": "REGALIA"},
        )
        self._accrue(other)

        def associate(index):
            return register_payment(
                context=OperationContext(empresa=self.company, usuario=self.user, origen="pg-test"),
                obligation=(self.obligation, other)[index], amount="600", date=movement.fecha,
                method="MOVIMIENTO_EXISTENTE", idempotency_key=f"part-{index}", existing_movement=movement,
            ).pk

        results = self._parallel(associate)
        self.assertEqual(sum(kind == "ok" for kind, _ in results), 1, results)
        self.assertEqual(sum(isinstance(value, ValidationError) for _, value in results), 1, results)
        self.assertEqual(PagoNomina.objects.get().monto, Decimal("600.00"))
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)
        self.assertEqual(AsientoContable.objects.filter(origen_tipo="PROVISION_REGALIA").count(), 2)
        self.assertEqual(AsientoContable.objects.exclude(origen_tipo="PROVISION_REGALIA").count(), 1)

    def test_two_requests_create_one_annual_obligation(self):
        annual = RegaliaPascual.objects.create(
            empresa=self.company, empleado=self.obligation.empleado, anio=2025, monto=Decimal("1000.00"),
            estado="PENDIENTE_PAGO", total_reconocido=Decimal("1000.00"), aprobado_por=self.user,
            aprobado_en=timezone.now(),
        )

        def create(_index):
            return ensure_regalia_obligation(
                context=OperationContext(empresa=self.company, usuario=self.user, origen="pg-test"),
                regalia=annual,
            ).pk

        results = self._parallel(create)
        self.assertEqual([kind for kind, _ in results], ["ok", "ok"], results)
        self.assertEqual(len({value for _, value in results}), 1)
        self.assertEqual(ObligacionPagoNomina.objects.filter(regalia=annual).count(), 1)

    @patch("nomina.payment_services.contabilizar_pago_nomina", wraps=contabilizar_pago_nomina)
    def test_payment_and_reversal_share_one_locked_balance(self, _accounting):
        # No se simula el saldo, el movimiento ni el bloqueo de la obligación.
        pk = self._pay(0, amount="400", key=lambda _: "original")

        def run(index):
            if index:
                return self._pay(index, amount="500", key=lambda _: "additional")
            with patch("contabilidad.services.timezone.localdate", return_value=date(2026, 12, 21)):
                return reverse_payment(
                    context=OperationContext(empresa=self.company, usuario=self.user, origen="pg-test"),
                    payment=PagoNomina.objects.get(pk=pk), reason="Compensación concurrente sintética",
                ).pk

        results = self._parallel(run)
        self.assertEqual([kind for kind, _ in results], ["ok", "ok"], results)
        self.obligation.refresh_from_db()
        self.bank.refresh_from_db()
        self.assertEqual(self.obligation.importe_pagado, Decimal("500.00"))
        self.assertEqual(self.obligation.regalia.total_pagado, Decimal("500.00"))
        self.assertEqual(self.bank.saldo, Decimal("9500.00"))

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
