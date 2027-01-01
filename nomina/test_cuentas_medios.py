"""Cobertura focal del mayor frente al efectivo y el banco reales del ensayo."""
from datetime import date
from decimal import Decimal
from django.test import TestCase

from contabilidad.api import ConfiguracionContableError
from contabilidad.models import AsientoContable, CuentaContable, ReglaContabilizacion
from nomina import test_payments_accounting as fixtures
from nomina.payment_services import register_payment
from tesoreria.models import MovimientoTesoreria


class ContrapartidaPagoTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.PayrollPaymentsAccountingTests.setUpTestData.__func__(cls)
        CuentaContable.objects.create(
            empresa=cls.company, plan=cls.plan, codigo="1103", nombre="Caja",
            tipo="ACTIVO", naturaleza="DEBITO", creado_por=cls.user,
        )
        cls.rule = ReglaContabilizacion.objects.get(empresa=cls.company, evento="PAGO_NOMINA")

    setUp = fixtures.PayrollPaymentsAccountingTests.setUp
    obligation = fixtures.PayrollPaymentsAccountingTests.obligation

    def configurar(self, mapa):
        self.rule.configuracion = {**self.rule.configuracion, "credito_por_medio": mapa}
        self.rule.save(update_fields=["configuracion"])

    def test_caja_y_transferencia_abonan_el_activo_correspondiente(self):
        self.configurar({"CAJA": "1103", "BANCO": "1101"})
        obligation = self.obligation()
        for clave, method, kwargs, codigo in (
            ("pago-caja", "EFECTIVO", {"cash": self.cash}, "1103"),
            ("pago-banco", "TRANSFERENCIA", {"account": self.bank}, "1101"),
        ):
            pago = register_payment(
                context=self.context, obligation=obligation, amount=Decimal("1000"),
                date=date(2026, 12, 20), method=method, idempotency_key=clave, **kwargs,
            )
            line = AsientoContable.objects.get(empresa=self.company, pk=pago.asiento_pago_id).lineas.get(credito__gt=0)
            self.assertEqual((line.cuenta.codigo, line.credito), (codigo, Decimal("1000")))
        self.cash.refresh_from_db()
        self.bank.refresh_from_db()
        self.assertEqual((self.cash.saldo, self.bank.saldo), (Decimal("99000"), Decimal("99000")))

    def test_mapa_incompleto_no_usa_credito_generico_ni_compromete_efectivo(self):
        obligation = self.obligation()
        for bad in (None, {}, {"BANCO": "1101"}, {"CAJA": "   "}, {"CAJA": "NO-DEFINIDA"}):
            with self.subTest(bad=bad):
                self.configurar(bad)
                with self.assertRaises(ConfiguracionContableError):
                    register_payment(
                        context=self.context, obligation=obligation, amount=Decimal("1000"),
                        date=date(2026, 12, 20), method="EFECTIVO", cash=self.cash,
                        idempotency_key="mismo-intento",
                    )
                obligation.refresh_from_db()
                self.cash.refresh_from_db()
                self.assertEqual(obligation.importe_pagado, Decimal(0))
                self.assertEqual(self.cash.saldo, Decimal("100000"))
                self.assertFalse(MovimientoTesoreria.objects.filter(empresa=self.company).exists())
                self.assertEqual(AsientoContable.objects.filter(empresa=self.company).count(), 1)
