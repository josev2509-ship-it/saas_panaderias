"""Transición real del esquema anterior, no simulación del registro Django."""
from datetime import date, datetime, timezone
from unittest.mock import patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from . import test_factoring_settlement as seed


class FechaMovimientoAnterior(TransactionTestCase):
    def migrar(self, destino):
        return MigrationExecutor(connection).migrate(destino).apps

    def test_f04_el_dia_de_migracion_no_es_fecha_acreditada(self):
        plan = MigrationExecutor(connection).loader.graph
        final = plan.leaf_nodes()
        self.addCleanup(self.migrar, final)
        seed.FactoringSettlementTest.setUpTestData.__func__(type(self))
        self.account = seed.FactoringSettlementTest.account.__get__(self)
        _, cuenta = self.account()
        anterior = self.migrar([("comercial", "0016_notacreditoventa_pdf_generado_en_and_more")])
        cesion = anterior.get_model("comercial", "CesionFactoring").objects.create(
            empresa_id=self.empresa.pk, numero="HIST-01", factor="Entidad de ensayo",
            cuenta_id=cuenta.pk, monto_cedido=500, porcentaje_anticipo=50,
        )
        antiguo = anterior.get_model("comercial", "MovimientoFactoring")
        self.assertNotIn("fecha_efectiva", {f.name for f in antiguo._meta.fields})
        mov = antiguo.objects.create(cesion=cesion, tipo="DEPOSITO", monto=250)
        sello = datetime(2026, 11, 1, 16, tzinfo=timezone.utc)
        antiguo.objects.filter(pk=mov.pk).update(fecha=sello)
        # Al llegar a 0022 estamos también en la situación de una base que ya
        # ejecutó 0017: guardar una fecha explícita que coincide con el día técnico.
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 30)):
            previa = self.migrar([("comercial", "0022_entidad_factoring")])
        registro = previa.get_model("comercial", "MovimientoFactoring")
        tecnica = registro.objects.get(pk=mov.pk).fecha_efectiva
        self.assertIsNotNone(tecnica)
        self.assertNotEqual(tecnica, sello.date())
        probado = registro.objects.create(
            cesion_id=cesion.pk, tipo="DEPOSITO", monto=45, fecha_efectiva=tecnica,
            clave_idempotencia="integracion-validada", referencia="DOC-ORIGINAL",
            creado_por_id=self.user.pk,
        )
        manual = registro.objects.create(
            cesion_id=cesion.pk, tipo="DEPOSITO", monto=5, fecha_efectiva=date(2026, 11, 9),
        )
        apps = self.migrar(final)
        actual = apps.get_model("comercial", "MovimientoFactoring")
        reconstruido = actual.objects.get(pk=mov.pk)
        self.assertEqual(reconstruido.fecha, sello)
        self.assertEqual(reconstruido.monto, 250)
        self.assertEqual(reconstruido.cesion_id, cesion.pk)
        self.assertIsNone(reconstruido.fecha_efectiva)
        self.assertEqual(reconstruido.fecha_tecnica_0017, tecnica)
        for registrado in (probado, manual):
            retenido = actual.objects.get(pk=registrado.pk)
            self.assertEqual(retenido.fecha_efectiva, registrado.fecha_efectiva)
            self.assertIsNone(retenido.fecha_tecnica_0017)
        self.assertEqual(actual.objects.count(), 3)
