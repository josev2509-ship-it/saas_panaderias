"""Las devoluciones reducen la cobertura utilizada a partir del día del retorno."""
from datetime import date
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from . import test_remesas as rem
from .remesas import remitir, revertir_remesa


class CoberturaTemporal(rem.Accounts, TestCase):
    def preparar_detalle(self):
        periodo = self.payroll.periodo
        periodo.hasta = date(2026, 12, 1)
        periodo.save(update_fields=["hasta"])

    def test_f03_cubre_tramos_futuros_y_solo_libera_lo_devuelto(self):
        activo = remitir(**self.data(fecha=date(2026, 12, 2), monto="800"))
        with patch("nomina.remesas.timezone.localdate", return_value=date(2026, 12, 5)):
            revertir_remesa(context=self.context, remesa=activo, motivo="Retorno del acreedor")
        # Al 1 y al 6 el saldo libre es 1000, pero entre el 2 y el 4 solo quedan 200.
        with self.assertRaises(ValidationError):
            remitir(**self.data(monto="201", fecha=date(2026, 12, 1), referencia="Superposición"))
        remitir(**self.data(monto="200", fecha=date(2026, 12, 3), referencia="Límite exacto"))
        self.balances(99800, 800, 2)
        remitir(**self.data(monto="800", fecha=date(2026, 12, 5), referencia="Mismo día del retorno"))
        self.balances(99000, 0, 3)

    def test_f03_retorno_no_cubre_remesa_anterior(self):
        datos = self.data(fecha=date(2026, 12, 2), monto="1000")
        with patch("nomina.remesas.timezone.localdate", return_value=date(2026, 12, 5)):
            original = remitir(**datos)
            retorno = revertir_remesa(context=self.context, remesa=original, motivo="Banco devuelve fondos")
        self.assertEqual(retorno.retorno.fecha, date(2026, 12, 5))
        self.assertEqual(retorno.contrapartida.fecha, retorno.retorno.fecha)
        self.balances(100000, 1000, 1)
        with self.assertRaises(ValidationError):
            remitir(**self.data(monto="1000", fecha=date(2026, 12, 3), referencia="Retroactiva"))
        self.balances(100000, 1000, 1)
        self.assertEqual(remitir(**datos).pk, original.pk)
        remitir(**self.data(monto="1000", fecha=date(2026, 12, 6), referencia="Tras retorno"))
        self.balances(99000, 0, 2)
