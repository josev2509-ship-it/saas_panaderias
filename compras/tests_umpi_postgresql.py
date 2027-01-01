from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.models import Cliente, CuentaPorCobrar, FacturaVenta
from conduces.models import Empresa
from contabilidad.models import CompensacionP2P, CuentaPorPagarEnterprise, FacturaProveedor
from core.application.operation_context import OperationContext
from compras.application.umpi import aplicar_aplicacion_umpi, proponer_aplicacion_umpi
from compras.models import Proveedor


@skipUnless(connection.vendor == "postgresql", "Requiere bloqueos reales de PostgreSQL.")
class AplicacionesUMPIPostgreSQLTest(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.user = User.objects.create_user("umpi-pg", password="x")
        self.user.user_permissions.add(Permission.objects.get(
            content_type__app_label="contabilidad", codename="aplicar_compensacion_p2p"
        ))
        self.empresa = Empresa.objects.create(
            usuario=self.user, nombre="UMPI PostgreSQL", modulo_compras=True
        )
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        self.moneda = MonedaEmpresa.objects.create(
            empresa=self.empresa, moneda=moneda, es_base=True
        )
        self.proveedor = Proveedor.objects.create(
            empresa=self.empresa, codigo="UMPI-PG", tipo_persona="JURIDICA",
            razon_social="UMPI PG", estado="ACTIVO", creado_por=self.user,
        )
        cliente = Cliente.objects.create(
            empresa=self.empresa, codigo="CLI-PG", tipo_cliente="CLIENTE_PRIVADO",
            nombre_comercial="Cliente PG", condicion_pago="CREDITO",
            moneda_comercial=self.moneda, creado_por=self.user,
        )
        hoy = timezone.localdate()
        factura_venta = FacturaVenta.objects.create(
            empresa=self.empresa, numero="FV-PG", cliente=cliente, moneda=self.moneda,
            fecha=hoy, vence_el=hoy + timedelta(days=30), estado="EMITIDA",
            total=10000, creado_por=self.user,
        )
        self.cxc = CuentaPorCobrar.objects.create(
            empresa=self.empresa, factura=factura_venta, cliente=cliente,
            moneda=self.moneda, fecha_emision=hoy, fecha_vencimiento=factura_venta.vence_el,
            monto_original=10000, saldo=10000, creado_por=self.user,
        )
        factura = FacturaProveedor.objects.create(
            empresa=self.empresa, proveedor=self.proveedor, numero="UMPI-PG-1",
            fecha=hoy, vence_el=hoy + timedelta(days=30), moneda=self.moneda,
            subtotal=3000, total=3000, estado="VALIDADA", creado_por=self.user,
        )
        self.cxp = CuentaPorPagarEnterprise.objects.create(
            empresa=self.empresa, factura=factura, proveedor=self.proveedor,
            moneda=self.moneda, monto_original=3000, saldo=3000,
            vence_el=factura.vence_el, estado="PENDIENTE", creado_por=self.user,
        )
        self.accounting = patch(
            "contabilidad.api.contabilizar_compensacion_p2p",
            return_value=SimpleNamespace(asiento_id=None),
        )
        self.accounting.start()
        self.addCleanup(self.accounting.stop)

    def _context(self, clave):
        return OperationContext(
            empresa=Empresa.objects.get(pk=self.empresa.pk),
            usuario=User.objects.get(pk=self.user.pk),
            clave_idempotente=clave,
        )

    def _proponer(self, clave, monto="2000"):
        return proponer_aplicacion_umpi(
            context=self._context(clave), proveedor_id=self.proveedor.pk,
            cuenta_cobrar_id=self.cxc.pk, moneda_id=self.moneda.pk,
            referencia=clave, fecha_documento=timezone.localdate(),
            lineas=[{"cuenta_pagar_id": self.cxp.pk, "monto": monto}],
            clave_idempotencia=clave,
        )

    def _parallel(self, callback):
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                return callback(index)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, index) for index in range(2)]
            resultados = []
            for future in futures:
                try:
                    resultados.append(("ok", future.result()))
                except Exception as exc:  # La excepción es parte de la evidencia concurrente.
                    resultados.append(("error", exc))
            return resultados

    def test_dos_aplicaciones_distintas_no_sobreaplican_una_cxp(self):
        lotes = [self._proponer(f"pg-distinta-{index}") for index in range(2)]
        resultados = self._parallel(
            lambda index: aplicar_aplicacion_umpi(
                context=self._context(f"aplicar-{index}"), aplicacion_id=lotes[index].pk
            ).pk
        )
        self.assertEqual([estado for estado, _ in resultados].count("ok"), 1)
        self.assertEqual([estado for estado, _ in resultados].count("error"), 1)
        self.assertTrue(any(isinstance(value, ValidationError) for estado, value in resultados if estado == "error"))
        self.cxp.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual((self.cxp.saldo, self.cxc.saldo), (Decimal("1000"), Decimal("8000")))

    def test_misma_aplicacion_concurrente_es_idempotente(self):
        lote = self._proponer("pg-misma", monto="1000")
        resultados = self._parallel(
            lambda index: aplicar_aplicacion_umpi(
                context=self._context(f"misma-{index}"), aplicacion_id=lote.pk
            ).pk
        )
        self.assertEqual([estado for estado, _ in resultados], ["ok", "ok"])
        self.assertEqual({value for _, value in resultados}, {lote.pk})
        self.assertEqual(CompensacionP2P.objects.filter(estado="APLICADA").count(), 1)
        self.cxp.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual((self.cxp.saldo, self.cxc.saldo), (Decimal("2000"), Decimal("9000")))

    def test_error_durante_aplicacion_revierte_toda_la_transaccion(self):
        lote = self._proponer("pg-rollback", monto="1000")
        with patch(
            "compras.application.umpi.aplicar_compensacion_aprobada",
            side_effect=ValidationError("rollback PostgreSQL"),
        ):
            with self.assertRaisesMessage(ValidationError, "rollback PostgreSQL"):
                aplicar_aplicacion_umpi(context=self._context("rollback"), aplicacion_id=lote.pk)
        self.cxp.refresh_from_db(); self.cxc.refresh_from_db(); lote.refresh_from_db()
        self.assertEqual((self.cxp.saldo, self.cxc.saldo, lote.estado),
                         (Decimal("3000"), Decimal("10000"), "PROPUESTA"))
        self.assertFalse(CompensacionP2P.objects.exists())
