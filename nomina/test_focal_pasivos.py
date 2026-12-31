"""Cotejo del egreso con el pasivo y fecha común de reversión."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from contabilidad.api import contabilizar
from contabilidad.models import AsientoContable, CuentaContable
from tesoreria.models import MovimientoTesoreria

from . import test_payments_accounting as base
from .payment_services import register_payment, reverse_payment


class PasivoYFechas(TestCase):
    @classmethod
    def setUpTestData(cls):
        base.PayrollPaymentsAccountingTests.setUpTestData.__func__(cls)

    setUp = base.PayrollPaymentsAccountingTests.setUp
    obligation = base.PayrollPaymentsAccountingTests.obligation
    dia = date(2026, 12, 20)

    def egreso(self, cargo, *, gasto=Decimal("0")):
        movimiento = MovimientoTesoreria.objects.create(
            empresa=self.company, cuenta=self.bank, tipo="EGRESO",
            fecha=self.dia, monto=Decimal("9000"), referencia="BANCO:FOCAL",
        )
        cuentas = CuentaContable.objects.filter(empresa=self.company, plan=self.plan)
        distribucion = [
            {"cuenta": cuentas.get(codigo=cargo), "debito": movimiento.monto - gasto},
            {"cuenta": cuentas.get(codigo="1101"), "credito": movimiento.monto},
        ]
        if gasto:
            distribucion.append({"cuenta": cuentas.get(codigo="5101"), "debito": gasto})
        asiento = contabilizar(
            context=self.context, origen_tipo="MOVIMIENTO_TESORERIA", origen_id=movimiento.pk,
            fecha=self.dia, moneda=self.currency, concepto="Egreso anterior",
            lineas=distribucion,
        )
        self.assertTrue(AsientoContable.objects.filter(
            pk=asiento.pk, total_debito=9000, total_credito=9000, estado="CONTABILIZADO"
        ).exists())
        return movimiento, asiento.pk

    def vincular(self, obligacion, egreso):
        return register_payment(
            context=self.context, obligation=obligacion, amount="9000", date=self.dia,
            method="MOVIMIENTO_EXISTENTE", idempotency_key="asociar", existing_movement=egreso,
        )

    def test_f01_gasto_no_cancela_neto(self):
        deuda = self.obligation()
        egreso, asiento = self.egreso("5101")
        self.assertEqual(deuda.importe_reconocido, 9000)
        with self.assertRaises(ValidationError):
            self.vincular(deuda, egreso)
        deuda.refresh_from_db()
        self.assertEqual(deuda.importe_pagado, 0)
        self.assertEqual(deuda.saldo_pendiente, 9000)
        self.assertFalse(deuda.pagos.exists())
        self.assertEqual(AsientoContable.objects.count(), 2)
        self.assertEqual(MovimientoTesoreria.objects.get().pk, egreso.pk)
        self.assertEqual(AsientoContable.objects.get(pk=asiento).estado, "CONTABILIZADO")

    def test_f01_asiento_valido_aplicado_una_sola_vez(self):
        deuda = self.obligation()
        mov, pk = self.egreso("2101")
        previo = AsientoContable.objects.get(pk=pk)
        bancario = self.vincular(deuda, mov)
        self.assertEqual(self.vincular(deuda, mov).pk, bancario.pk)
        self.assertEqual(bancario.asiento_pago_id, previo.pk)
        self.assertEqual(AsientoContable.objects.count(), 2)
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)
        deuda.refresh_from_db()
        self.assertEqual(deuda.saldo_pendiente, 0)

    def test_f01_no_exceder_debito_disponible_de_un_egreso_mixto(self):
        deuda = self.obligation()
        salida, _ = self.egreso("2101", gasto=Decimal("5000"))

        def parte(clave, importe):
            return register_payment(
                context=self.context, obligation=deuda, amount=importe, date=self.dia,
                method="MOVIMIENTO_EXISTENTE", idempotency_key=clave, existing_movement=salida,
            )

        parte("parcial-1", "3000")
        with self.assertRaisesMessage(ValidationError, "pasivo del neto"):
            parte("parcial-2", "1001")
        deuda.refresh_from_db()
        self.assertEqual(deuda.importe_pagado, 3000)
        parte("parcial-3", "1000")
        deuda.refresh_from_db()
        self.assertEqual(deuda.saldo_pendiente, 5000)
        self.assertEqual(AsientoContable.objects.count(), 2)
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)

    def test_f02_no_anticipar_reverso_ni_duplicar_registros(self):
        deuda = self.obligation()
        pago = register_payment(
            context=self.context, obligation=deuda, amount="4000", date=self.dia,
            method="TRANSFERENCIA", idempotency_key="egreso-sin-repetir", account=self.bank,
        )
        with patch("nomina.payment_services.timezone.localdate", return_value=date(2026, 12, 19)):
            with self.assertRaises(ValidationError):
                reverse_payment(context=self.context, payment=pago, reason="Previo al movimiento")
        pago.refresh_from_db()
        self.assertEqual(pago.estado, "EFECTIVO")
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)
        self.assertEqual(AsientoContable.objects.count(), 2)

    def test_f02_retorno_y_contrapartida_en_fecha_efectiva(self):
        deuda = self.obligation()
        pago = register_payment(
            context=self.context, obligation=deuda, amount="4000", date=self.dia,
            method="TRANSFERENCIA", idempotency_key="pago-ordinario", account=self.bank,
        )
        primer = reverse_payment(context=self.context, payment=pago, reason="Retorno documentado")
        reverso = AsientoContable.objects.get(pk=primer.asiento_reverso_id)
        self.assertEqual(reverso.fecha, date(2026, 12, 22))
        self.assertEqual(primer.movimiento_reverso.fecha, reverso.fecha)
        self.assertEqual(primer.movimiento_tesoreria.fecha, self.dia)
        self.assertEqual(AsientoContable.objects.get(pk=pago.asiento_pago_id).fecha, self.dia)
        segundo = reverse_payment(context=self.context, payment=pago, reason="Reintento de retorno")
        self.assertEqual(segundo.asiento_reverso_id, reverso.pk)
        self.assertEqual(segundo.movimiento_reverso_id, primer.movimiento_reverso_id)
        self.assertEqual(MovimientoTesoreria.objects.count(), 2)
