"""Concurrencia real de la envoltura web; nunca se certifica sobre SQLite."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import connection, connections
from django.test import RequestFactory, TransactionTestCase

from . import test_cartera_08a as datos
from .operaciones_08a import _aplicar


@skipUnless(connection.vendor == "postgresql", "Requiere bloqueo PostgreSQL real.")
class CarteraPostgreSQLTests(TransactionTestCase):
    def setUp(self):
        datos.escenario(self)

    def paralelos(self, key, amount):
        from decimal import Decimal
        barrier = Barrier(2)

        def run(i):
            connections.close_all()
            try:
                req=RequestFactory().post(datos.pay(self.account))
                req.user=get_user_model().objects.get(pk=self.user.pk)
                payload=datos.amounts(self.account,self.bank,Decimal(amount))
                payload.update(cuenta=self.account, cuenta_bancaria=self.bank)
                barrier.wait(timeout=15)
                return _aplicar(req,self.empresa,payload,key(i))
            except (ValidationError,ObjectDoesNotExist):
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            result=list(executor.map(run,(0,1)))
        self.assertEqual(datos.OrdenPago.objects.count(),1)
        self.assertEqual(datos.AplicacionPago.objects.count(),1)
        self.assertEqual(datos.MovimientoTesoreria.objects.count(),1)
        self.account.refresh_from_db()
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.saldo,Decimal("80000")-Decimal(amount))
        self.assertEqual(self.account.saldo,Decimal("10000")-Decimal(amount))
        return result

    def test_reenvio_misma_reserva_una_aplicacion(self):
        key=str(uuid4())
        pk=datos.OrdenPago.objects.count()
        result=self.paralelos(lambda i:key,"4000")
        self.assertEqual(pk,0)
        self.assertEqual(result,[datos.OrdenPago.objects.get().pk]*2)

    def test_dos_egresos_sobre_mismo_saldo_no_sobrepagan(self):
        self.assertEqual(self.paralelos(lambda i:str(uuid4()),"6000").count(None),1)
