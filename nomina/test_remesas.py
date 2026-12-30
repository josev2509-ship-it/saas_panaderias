from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from hashlib import sha256
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from compras.models import Proveedor
from contabilidad.models import AsientoContable, PeriodoContable, ReglaContabilizacion
from core.application.operation_context import OperationContext
from conduces.models import Empresa
from tesoreria.models import CuentaBancariaEmpresa, MovimientoTesoreria

from . import test_payments_accounting as seed
from .models import RemesaNomina
from .remesas import remitir, revertir_remesa, terceros


class Accounts:
    def preparar_detalle(self):
        """Antes del servicio canónico de reconocimiento, nunca se cambia el diario creado."""

    def setUp(self):
        seed.PayrollPaymentsAccountingTests.setUpTestData.__func__(type(self))
        self.context = OperationContext(empresa=self.company, usuario=self.user, origen="nomina.ensayo")
        self.preparar_detalle()
        self.due = seed.PayrollPaymentsAccountingTests.obligation(self)
        self.creditors = [
            Proveedor.objects.create(empresa=self.company, codigo=code, razon_social="Laboratorio " + code,
                                     tipo_persona="GUBERNAMENTAL", estado="ACTIVO") for code in ("A", "B")
        ]
        self.rule = ReglaContabilizacion.objects.create(
            empresa=self.company, evento="REMESA_NOMINA", activa=True, creado_por=self.user,
            configuracion={"acreedores": {"2102": self.creditors[0].pk, "2103": self.creditors[1].pk},
                           "bancos": {str(self.bank.pk): "1101"}},
        )
        self.rows = terceros(self.due)
        self.assertEqual([x["pendiente"] for x in self.rows], [getattr(self,"tercero",1000),2000])
        self.client.force_login(self.user)
        clock = patch("nomina.remesas.timezone.localdate", return_value=date(2026, 12, 31))
        clock.start()
        self.addCleanup(clock.stop)

    def data(self, **kw):
        return dict(dict(context=self.context, obligacion=self.due, linea=self.rows[0]["linea"],
                         monto=Decimal("600.00"), fecha=date(2026, 12, 31), referencia="Control laboratorio",
                         clave=uuid4(), cuenta=self.bank, acreedor=self.creditors[0]), **kw)

    def balances(self, saldo, liability, count):
        self.bank.refresh_from_db()
        self.due.refresh_from_db()
        self.assertEqual(self.bank.saldo, Decimal(saldo))
        self.assertEqual(self.due.importe_pagado, 0)
        self.assertEqual(terceros(self.due)[0]["pendiente"], Decimal(liability))
        self.assertEqual(RemesaNomina.objects.count(), count)
        self.assertFalse(self.due.pagos.exists())


class RemesasTests(Accounts, TestCase):
    def test_partial_idempotent_reversal_and_original(self):
        data = self.data()
        r = remitir(**data)
        self.assertEqual(remitir(**data).pk, r.pk)
        self.assertEqual(r.egreso.referencia, f"REMESA_NOMINA:{r.pk}")
        self.assertEqual(r.egreso.remesa_nomina.obligacion_id, self.due.pk)
        self.assertEqual(r.asiento.total_debito, 600)
        self.assertEqual(r.asiento.lineas.get(debito=600).cuenta.codigo, "2102")
        self.assertEqual(r.asiento.lineas.get(credito=600).cuenta.codigo, "1101")
        self.balances(99400, 400, 1)
        for other in (dict(monto=100), dict(clave=uuid4()), dict(monto=401, clave=uuid4(), referencia="otra")):
            with self.assertRaises(ValidationError):
                remitir(**{**data, **other})
        from contabilidad.services import revertir_asiento
        for original in (r.asiento, r.linea.asiento):
            with self.assertRaises(ValidationError):
                revertir_asiento(context=self.context, asiento=original, motivo="Fuera de origen")
        self.balances(99400, 400, 1)
        args = dict(context=self.context, remesa=r, motivo="Prueba documentada")
        new = revertir_remesa(**args)
        self.assertEqual(new.contrapartida.reversa_de.asiento_origen_id, r.asiento_id)
        self.assertEqual(new.retorno.fecha, new.contrapartida.fecha)
        self.assertEqual(revertir_remesa(**args).retorno_id, new.retorno_id)
        self.assertEqual(remitir(**data).retorno_id, new.retorno_id)
        self.balances(100000, 1000, 1)
        self.assertEqual(bytes(new.comprobante), bytes(r.comprobante))
        self.assertEqual(new.sha256, sha256(bytes(new.comprobante)).hexdigest())
        self.assertEqual(MovimientoTesoreria.objects.count(), 2)

    def test_closed_and_failure_after_journal_leave_no_egress(self):
        period = PeriodoContable.objects.get(empresa=self.company, mes=12, anio=2026)
        period.estado = "CERRADO"
        period.save()
        with self.assertRaises(ValidationError):
            remitir(**self.data())
        period.estado = "ABIERTO"
        period.save()
        for hook in ("contabilizar", "_receipt", "_audit"):
            with patch("nomina.remesas." + hook, side_effect=RuntimeError("simulado")):
                with self.assertRaises(RuntimeError):
                    remitir(**self.data())
            self.balances(100000, 1000, 0)
            self.assertFalse(MovimientoTesoreria.objects.exists())
            self.assertFalse(AsientoContable.objects.filter(origen_tipo="REMESA_NOMINA").exists())

    def test_foreign_and_inactive_or_incorrect_bank_and_creditor(self):
        other = Empresa.objects.create(nombre="Aislada", rnc="101070084",
                                       usuario=User.objects.create_user("empresa-lab-2"), modulo_nomina=True)
        foreign = Proveedor.objects.create(empresa=other, codigo="A", tipo_persona="JURIDICA",
                                           razon_social="Entidad ajena", estado="ACTIVO")
        for creditor in (foreign, self.creditors[1]):
            with self.assertRaises(ValidationError):
                remitir(**self.data(acreedor=creditor))
        with self.assertRaises(ValidationError):
            remitir(**self.data(linea=self.rows[0]["linea"].asiento.lineas.get(credito=9000)))
        for key, value in (("activa", False), ("empresa", other)):
            CuentaBancariaEmpresa.objects.filter(pk=self.bank.pk).update(**{key: value})
            with self.assertRaises(ValidationError):
                remitir(**self.data())
            CuentaBancariaEmpresa.objects.filter(pk=self.bank.pk).update(activa=True, empresa=self.company)
        self.currency.es_base = False
        self.currency.save()
        with self.assertRaises(ValidationError):
            remitir(**self.data())
        self.balances(100000, 1000, 0)

    def test_egreso_cannot_be_reclassified_as_salary(self):
        from .payment_services import register_payment
        r = remitir(**self.data())
        with self.assertRaisesMessage(ValidationError, "No se puede reaplicar"):
            register_payment(
                context=self.context, obligation=self.due, existing_movement=r.egreso,
                amount="600", date=r.fecha, method="MOVIMIENTO_EXISTENTE", idempotency_key="salary-reuse",
            )
        self.balances(99400, 400, 1)
        self.assertEqual(r.egreso.fecha, r.fecha)

    def test_classification_does_not_include_own_asset_or_net(self):
        self.assertEqual([row["concepto"] for row in self.rows], ["RETENCION", "APORTES"])
        self.assertNotIn(self.due.asiento_reconocimiento_id, (None, 0))
        self.assertEqual(sum(x["pendiente"] for x in self.rows), Decimal("3000"))
        self.assertEqual(self.due.saldo_pendiente, Decimal("9000"))

    def test_restrictions_and_blocked_origin(self):
        creditor = self.creditors[0]
        creditor.bloqueado = True
        creditor.save()
        with self.assertRaises(ValidationError):
            remitir(**self.data())
        creditor.bloqueado = False
        creditor.save()
        for amount in ("0", "-1", "0.007", "NaN", "2001", "Infinity"):
            with self.assertRaises(ValidationError):
                remitir(**self.data(monto=amount))
        with self.assertRaises(ValidationError):
            remitir(**self.data(fecha=date(2026, 12, 30)))
        self.bank.activa = False
        self.bank.save(update_fields=["activa"])
        with self.assertRaises(ValidationError):
            remitir(**self.data())
        self.balances(100000, 1000, 0)

    def test_conciliation_and_period_block_reversal(self):
        op = remitir(**self.data())
        args = dict(context=self.context, remesa=op, motivo="Devolución pendiente de acreditar")
        op.egreso.conciliado = True
        op.egreso.save(update_fields=["conciliado"])
        with self.assertRaises(ValidationError):
            revertir_remesa(**args)
        op.egreso.conciliado = False
        op.egreso.save(update_fields=["conciliado"])
        period = op.asiento.periodo
        period.estado = "CERRADO"
        period.save()
        with self.assertRaises(ValidationError):
            revertir_remesa(**args)
        period.estado = "ABIERTO"
        period.save()
        with patch("nomina.remesas.revertir_egreso", side_effect=RuntimeError("fallo al devolver")):
            with self.assertRaises(RuntimeError):
                revertir_remesa(**args)
        op.asiento.refresh_from_db()
        self.assertEqual(op.asiento.estado, "CONTABILIZADO")
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)
        self.balances(99400, 400, 1)

    def test_direct_permissions_and_private_receipt(self):
        url = reverse("nomina:remesas", args=[self.due.pk])
        self.assertContains(self.client.get(url), "Registrar remesa")
        r = remitir(**self.data())
        receipt = reverse("nomina:remesa_pdf", args=[r.pk])
        self.assertEqual(self.client.get(receipt).content, bytes(r.comprobante))
        self.assertContains(self.client.get(url), receipt)
        self.user.is_superuser = False
        self.user.save(update_fields=["is_superuser"])
        plain = User.objects.get(pk=self.user.pk)
        with self.assertRaises(PermissionDenied):
            remitir(**self.data(context=OperationContext(empresa=self.company, usuario=plain, origen="nomina.test")))
        self.assertEqual(self.client.get(receipt).status_code, 403)
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.assertEqual(self.client.post(reverse("nomina:remesa_revertir", args=[r.pk])).status_code, 403)
        self.balances(99400, 400, 1)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentRemittanceTests(Accounts, TransactionTestCase):
    def test_two_keys_one_balance(self):
        self.assertEqual(connection.vendor, "postgresql")
        barrier = Barrier(2, timeout=12)

        def worker(n):
            connections.close_all()
            try:
                op = OperationContext(empresa=self.company, usuario=User.objects.get(pk=self.user.pk), origen="nomina.test")
                barrier.wait()
                remitir(**self.data(context=op, referencia=f"carrera-{n}"))
                return "aplicada"
            except ValidationError as error:
                if "cobertura" not in str(error):
                    raise
                return "rechazada"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(worker, range(2)), ["aplicada", "rechazada"])
        self.balances(99400, 400, 1)
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)
        self.assertEqual(AsientoContable.objects.filter(origen_tipo="REMESA_NOMINA").count(), 1)
