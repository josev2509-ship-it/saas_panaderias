from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest import SkipTest

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.factoring_settlement import (
    cerrar_factoring,
    confirmar_condiciones_liquidacion,
    reabrir_factoring,
    registrar_movimiento_factoring,
    revertir_movimiento_factoring,
)
from comercial.application.o2c_full import solicitar_factoring
from comercial.models import (
    CesionFactoring,
    CierreFactoring,
    Cliente,
    CuentaPorCobrar,
    FacturaVenta,
    MovimientoFactoring,
)
from conduces.models import Empresa
from core.application.operation_context import OperationContext


class FactoringSettlementPostgreSQLTest(TransactionTestCase):
    reset_sequences = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connection.vendor != "postgresql":
            raise SkipTest("Requiere una base PostgreSQL aislada.")

    def setUp(self):
        self.user = User.objects.create_superuser("fact-pg", "fact-pg@example.invalid", "x")
        self.empresa = Empresa.objects.create(usuario=self.user, nombre="Factoring PostgreSQL")
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        self.moneda = MonedaEmpresa.objects.create(
            empresa=self.empresa, moneda=moneda, es_base=True
        )
        self.cliente = Cliente.objects.create(
            empresa=self.empresa,
            codigo="FACT-PG",
            tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente PostgreSQL",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=self.moneda,
            creado_por=self.user,
        )
        factura = FacturaVenta.objects.create(
            empresa=self.empresa,
            numero="FACT-PG-1",
            cliente=self.cliente,
            moneda=self.moneda,
            fecha=timezone.localdate(),
            vence_el=timezone.localdate() + timedelta(days=30),
            estado="EMITIDA",
            total=Decimal("800"),
            creado_por=self.user,
        )
        self.cuenta = CuentaPorCobrar.objects.create(
            empresa=self.empresa,
            factura=factura,
            cliente=self.cliente,
            moneda=self.moneda,
            fecha_emision=factura.fecha,
            fecha_vencimiento=factura.vence_el,
            monto_original=Decimal("800"),
            saldo=Decimal("800"),
            creado_por=self.user,
        )
        self.cesion = solicitar_factoring(
            context=self._context("crear"),
            cuenta_id=self.cuenta.pk,
            factor="Factor PostgreSQL",
            monto=Decimal("800"),
            modalidad_anticipo="MONTO_FIJO",
            monto_anticipo=Decimal("500"),
            referencia_contrato="PG-CONTRATO",
        )

    def _context(self, key):
        return OperationContext(
            empresa=self.empresa, usuario=self.user, clave_idempotente=key
        )

    def _thread_context(self, key):
        empresa = Empresa.objects.get(pk=self.empresa.pk)
        usuario = User.objects.get(pk=self.user.pk)
        return OperationContext(empresa=empresa, usuario=usuario, clave_idempotente=key)

    def _parallel(self, callback):
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                return "ok", callback(index)
            except ValidationError as exc:
                return "business", str(exc)
            except Exception as exc:
                return "technical", f"{type(exc).__name__}: {exc}"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    def _ready(self):
        registrar_movimiento_factoring(
            context=self._context("dep-inicial"),
            cesion_id=self.cesion.pk,
            tipo="DEPOSITO",
            monto=Decimal("800"),
            referencia="PG-DEP-1",
        )
        registrar_movimiento_factoring(
            context=self._context("estado"),
            cesion_id=self.cesion.pk,
            tipo="PAGO_ESTADO",
            monto=Decimal("800"),
            referencia="PG-ESTADO",
        )
        confirmar_condiciones_liquidacion(
            context=self._context("terminos"),
            cesion_id=self.cesion.pk,
            modalidad_comision="MONTO_FIJO",
            base_comision=Decimal("800"),
            comision_final=Decimal("0"),
            referencia="PG-LIQ",
        )
        self.cesion.refresh_from_db()

    def test_dos_cierres_concurrentes_producen_un_unico_cierre_vigente(self):
        self._ready()
        version = self.cesion.version_operativa

        def close(index):
            return cerrar_factoring(
                context=self._thread_context(f"cierre-{index}"),
                cesion_id=self.cesion.pk,
                version_esperada=version,
            ).pk

        results = self._parallel(close)
        self.assertFalse([item for item in results if item[0] == "technical"], results)
        self.assertEqual(CierreFactoring.objects.filter(cesion=self.cesion).count(), 1)
        self.assertEqual(CierreFactoring.objects.filter(cesion=self.cesion, estado="VIGENTE").count(), 1)
        self.assertEqual(sorted(item[0] for item in results), ["business", "ok"])

    def test_mismo_deposito_concurrente_es_idempotente(self):
        def deposit(_):
            return registrar_movimiento_factoring(
                context=self._thread_context("deposito-misma-clave"),
                cesion_id=self.cesion.pk,
                tipo="DEPOSITO",
                monto=Decimal("500"),
                referencia="PG-DEP-IDEM",
            ).pk

        results = self._parallel(deposit)
        self.assertEqual([item[0] for item in results], ["ok", "ok"])
        self.assertEqual(results[0][1], results[1][1])
        self.assertEqual(MovimientoFactoring.objects.filter(cesion=self.cesion).count(), 1)

    def test_misma_clave_con_contenido_distinto_no_duplica(self):
        def deposit(index):
            return registrar_movimiento_factoring(
                context=self._thread_context("deposito-conflicto"),
                cesion_id=self.cesion.pk,
                tipo="DEPOSITO",
                monto=Decimal("500") + index,
                referencia=f"PG-CONFLICTO-{index}",
            ).pk

        results = self._parallel(deposit)
        self.assertFalse([item for item in results if item[0] == "technical"], results)
        self.assertEqual(sorted(item[0] for item in results), ["business", "ok"])
        self.assertEqual(MovimientoFactoring.objects.filter(cesion=self.cesion).count(), 1)

    def test_cierre_frente_ultimo_deposito_no_cierra_lectura_obsoleta(self):
        registrar_movimiento_factoring(
            context=self._context("estado-previo"),
            cesion_id=self.cesion.pk,
            tipo="PAGO_ESTADO",
            monto=Decimal("800"),
            referencia="PG-ESTADO-2",
        )
        confirmar_condiciones_liquidacion(
            context=self._context("terminos-previos"),
            cesion_id=self.cesion.pk,
            modalidad_comision="MONTO_FIJO",
            base_comision=Decimal("800"),
            comision_final=Decimal("0"),
            referencia="PG-LIQ-2",
        )
        self.cesion.refresh_from_db()
        version = self.cesion.version_operativa

        def operate(index):
            if index == 0:
                return cerrar_factoring(
                    context=self._thread_context("cierre-vs-deposito"),
                    cesion_id=self.cesion.pk,
                    version_esperada=version,
                ).pk
            return registrar_movimiento_factoring(
                context=self._thread_context("ultimo-deposito"),
                cesion_id=self.cesion.pk,
                tipo="DEPOSITO",
                monto=Decimal("800"),
                referencia="PG-ULTIMO",
            ).pk

        results = self._parallel(operate)
        self.assertFalse([item for item in results if item[0] == "technical"], results)
        self.assertEqual(MovimientoFactoring.objects.filter(cesion=self.cesion, tipo="DEPOSITO").count(), 1)
        self.assertFalse(CierreFactoring.objects.filter(cesion=self.cesion).exists())

    def test_cierre_frente_reversion_conserva_orden_serial(self):
        self._ready()
        deposito = MovimientoFactoring.objects.get(cesion=self.cesion, tipo="DEPOSITO")
        version = self.cesion.version_operativa

        def operate(index):
            if index == 0:
                return cerrar_factoring(
                    context=self._thread_context("cierre-vs-reverso"),
                    cesion_id=self.cesion.pk,
                    version_esperada=version,
                ).pk
            return revertir_movimiento_factoring(
                context=self._thread_context("reverso-vs-cierre"),
                cesion_id=self.cesion.pk,
                movimiento_id=deposito.pk,
                motivo="Prueba concurrente",
            ).pk

        results = self._parallel(operate)
        self.assertFalse([item for item in results if item[0] == "technical"], results)
        self.cesion.refresh_from_db()
        if self.cesion.estado == "LIQUIDADA":
            self.assertFalse(MovimientoFactoring.objects.filter(reverso_de=deposito).exists())
        else:
            self.assertTrue(MovimientoFactoring.objects.filter(reverso_de=deposito).exists())
            self.assertFalse(CierreFactoring.objects.filter(cesion=self.cesion, estado="VIGENTE").exists())

    def test_rollback_de_cierre_no_deja_estado_sin_registro(self):
        self._ready()
        version = self.cesion.version_operativa
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                cerrar_factoring(
                    context=self._context("cierre-rollback"),
                    cesion_id=self.cesion.pk,
                    version_esperada=version,
                )
                raise RuntimeError("fallo controlado")
        self.cesion.refresh_from_db()
        self.assertNotEqual(self.cesion.estado, "LIQUIDADA")
        self.assertFalse(CierreFactoring.objects.filter(cesion=self.cesion).exists())

    def test_reenvio_reapertura_antigua_no_afecta_cierre_nuevo(self):
        self._ready()
        cierre_a = cerrar_factoring(
            context=self._context("close-A"),
            cesion_id=self.cesion.pk,
            version_esperada=self.cesion.version_operativa,
        )
        reabrir_factoring(
            context=self._context("open-A"),
            cesion_id=self.cesion.pk,
            cierre_id=cierre_a.pk,
            motivo="Ajuste A",
        )
        self.cesion.refresh_from_db()
        cierre_b = cerrar_factoring(
            context=self._context("close-B"),
            cesion_id=self.cesion.pk,
            version_esperada=self.cesion.version_operativa,
        )

        def reopen(_):
            return reabrir_factoring(
                context=self._thread_context("open-A"),
                cesion_id=self.cesion.pk,
                cierre_id=cierre_a.pk,
                motivo="Ajuste A",
            ).pk

        results = self._parallel(reopen)
        self.assertEqual([item[0] for item in results], ["ok", "ok"])
        self.cesion.refresh_from_db()
        cierre_b.refresh_from_db()
        self.assertEqual((self.cesion.estado, cierre_b.estado), ("LIQUIDADA", "VIGENTE"))
