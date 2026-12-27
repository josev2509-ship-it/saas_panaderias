from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.legacy_cxc import cancelar_cxc_factura_historica, crear_cxc_factura_historica
from comercial.application.o2c_full import aplicar_cobro, emitir_nota_venta, registrar_cobro, solicitar_factoring
from comercial.models import AplicacionCobro, CesionFactoring, Cliente, CuentaPorCobrar, FacturaVenta, MovimientoCxC, NotaCreditoVenta
from conduces.models import ComprobanteFiscal, Empresa, Factura
from core.application.operation_context import OperationContext


class FinancialPostgreSQLConcurrencyTest(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.assertEqual(connections["default"].vendor, "postgresql")
        self.user = User.objects.create_superuser("pg-fin", "pg-fin@example.invalid", "x")
        self.empresa = Empresa.objects.create(usuario=self.user, nombre="Finanzas PostgreSQL")
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        self.moneda = MonedaEmpresa.objects.create(empresa=self.empresa, moneda=moneda, es_base=True)
        self.cliente = Cliente.objects.create(
            empresa=self.empresa,
            codigo="PG-FIN",
            tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente sintético",
            rnc_cedula="101000001",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=self.moneda,
            creado_por=self.user,
        )
        self.factura = FacturaVenta.objects.create(
            empresa=self.empresa,
            numero="PG-F-1",
            cliente=self.cliente,
            moneda=self.moneda,
            fecha=timezone.localdate(),
            vence_el=timezone.localdate(),
            estado="EMITIDA",
            subtotal=100,
            total=100,
            creado_por=self.user,
        )
        self.cuenta = CuentaPorCobrar.objects.create(
            empresa=self.empresa,
            factura=self.factura,
            cliente=self.cliente,
            moneda=self.moneda,
            fecha_emision=timezone.localdate(),
            fecha_vencimiento=timezone.localdate(),
            monto_original=100,
            saldo=100,
            creado_por=self.user,
        )

    def _parallel(self, callback):
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                return callback(index)
            except ValidationError as exc:
                return "business", str(exc)
            except Exception as exc:
                return "technical", f"{type(exc).__name__}: {exc}"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(run, range(2)))

    def _assert_no_technical_errors(self, resultados):
        tecnicos = [detalle for tipo, detalle in resultados if tipo == "technical"]
        self.assertEqual(tecnicos, [], tecnicos)

    def _recibos(self, monto):
        return [
            registrar_cobro(
                context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente=f"recibo-{monto}-{i}"),
                cliente=self.cliente,
                moneda=self.moneda,
                monto=monto,
                metodo="TRANSFERENCIA",
            )
            for i in range(2)
        ]

    def _aplicar_concurrentemente(self, cuenta, monto):
        recibos = self._recibos(monto)

        def aplicar(index):
            cuenta_id = aplicar_cobro(
                context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente=f"aplicar-{monto}-{index}"),
                recibo_id=recibos[index].pk,
                cuenta_id=cuenta.pk,
                monto=monto,
            ).pk
            return "ok", cuenta_id

        return recibos, self._parallel(aplicar)

    def _factura_historica(self, sufijo, *, elegible=True):
        comprobante = None
        if elegible:
            comprobante = ComprobanteFiscal.objects.create(
                empresa=self.empresa,
                tipo="B15",
                ncf=f"B15{sufijo:08d}",
                fecha_validez=timezone.localdate() + timedelta(days=30),
                usado=True,
            )
        return Factura.objects.create(
            empresa=self.empresa,
            comprobante=comprobante,
            cliente_nombre=self.cliente.nombre_comercial,
            cliente_rnc=self.cliente.rnc_cedula,
            fecha_factura=timezone.localdate(),
            fecha_inicio=timezone.localdate(),
            fecha_fin=timezone.localdate(),
            total=100,
            estado="emitida",
        )

    def test_cobros_concurrentes_no_sobreaplican_la_cuenta(self):
        recibos, resultados = self._aplicar_concurrentemente(self.cuenta, Decimal("75"))
        self._assert_no_technical_errors(resultados)
        self.cuenta.refresh_from_db()
        self.assertEqual(self.cuenta.saldo, Decimal("25"))
        self.assertEqual(sorted(tipo for tipo, _ in resultados), ["business", "ok"])
        self.assertEqual(AplicacionCobro.objects.filter(cuenta=self.cuenta).count(), 1)
        self.assertEqual(MovimientoCxC.objects.filter(cuenta=self.cuenta, tipo="COBRO").count(), 1)
        estados = sorted((r.monto_aplicado, r.estado) for r in type(recibos[0]).objects.filter(pk__in=[r.pk for r in recibos]))
        self.assertEqual(estados, [(Decimal("0"), "REGISTRADO"), (Decimal("75"), "APLICADO")])

    def test_dos_cobros_de_cincuenta_liquidan_sin_perdidas(self):
        recibos, resultados = self._aplicar_concurrentemente(self.cuenta, Decimal("50"))
        self._assert_no_technical_errors(resultados)
        self.assertEqual([tipo for tipo, _ in resultados], ["ok", "ok"])
        self.cuenta.refresh_from_db()
        self.assertEqual((self.cuenta.saldo, self.cuenta.estado), (Decimal("0"), "COBRADA"))
        self.assertEqual(AplicacionCobro.objects.filter(cuenta=self.cuenta).count(), 2)
        self.assertEqual(MovimientoCxC.objects.filter(cuenta=self.cuenta, tipo="COBRO").count(), 2)
        self.assertTrue(all(r.estado == "APLICADO" for r in type(recibos[0]).objects.filter(pk__in=[r.pk for r in recibos])))

    def test_cobros_concurrentes_funcionan_para_origen_historico(self):
        factura = self._factura_historica(1)
        cuenta, creada = crear_cxc_factura_historica(factura_id=factura.pk, usuario=self.user)
        self.assertTrue(creada)
        _, resultados = self._aplicar_concurrentemente(cuenta, Decimal("75"))
        self._assert_no_technical_errors(resultados)
        cuenta.refresh_from_db()
        self.assertEqual(cuenta.saldo, Decimal("25"))
        self.assertEqual(sorted(tipo for tipo, _ in resultados), ["business", "ok"])

    def test_factoring_concurrente_crea_una_sola_cesion(self):
        def solicitar(index):
            cesion_id = solicitar_factoring(
                context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente=f"factor-{index}"),
                cuenta_id=self.cuenta.pk,
                factor="Factor sintético",
                porcentaje=Decimal("80"),
            ).pk
            return "ok", cesion_id

        resultados = self._parallel(solicitar)
        self._assert_no_technical_errors(resultados)
        self.assertEqual(CesionFactoring.objects.filter(cuenta=self.cuenta).count(), 1)
        self.assertEqual(sorted(tipo for tipo, _ in resultados), ["business", "ok"])
        self.assertIn("ya tiene una cesión", next(detalle for tipo, detalle in resultados if tipo == "business"))

    def test_creacion_historica_es_elegible_repetible_y_admite_comprobante_nulo(self):
        factura = self._factura_historica(2)
        primera, creada = crear_cxc_factura_historica(factura_id=factura.pk, usuario=self.user)
        segunda, repetida = crear_cxc_factura_historica(factura_id=factura.pk, usuario=self.user)
        self.assertTrue(creada)
        self.assertFalse(repetida)
        self.assertEqual(primera.pk, segunda.pk)
        no_elegible = self._factura_historica(3, elegible=False)
        cuenta, creada = crear_cxc_factura_historica(factura_id=no_elegible.pk, usuario=self.user)
        self.assertIsNone(cuenta)
        self.assertFalse(creada)

    def test_postgresql_rechaza_cxc_con_dos_origenes_o_sin_origen(self):
        factura_historica = self._factura_historica(4)
        factura_o2c = FacturaVenta.objects.create(
            empresa=self.empresa,
            numero="PG-F-XOR",
            cliente=self.cliente,
            moneda=self.moneda,
            fecha=timezone.localdate(),
            vence_el=timezone.localdate(),
            estado="EMITIDA",
            total=100,
            creado_por=self.user,
        )
        base = dict(
            empresa=self.empresa,
            cliente=self.cliente,
            moneda=self.moneda,
            fecha_emision=timezone.localdate(),
            fecha_vencimiento=timezone.localdate(),
            monto_original=100,
            saldo=100,
            creado_por=self.user,
        )
        for origenes in ({"factura": factura_o2c, "factura_historica": factura_historica}, {}):
            with self.assertRaises(IntegrityError) as error:
                with transaction.atomic():
                    CuentaPorCobrar.objects.create(**base, **origenes)
            self.assertIn("o2c_cxc_un_origen_ck", str(error.exception))

        historica_valida, creada = crear_cxc_factura_historica(factura_id=factura_historica.pk, usuario=self.user)
        self.assertTrue(creada)
        self.assertEqual(historica_valida.factura_historica_id, factura_historica.pk)
        self.assertEqual(self.cuenta.factura_id, self.factura.pk)

    def test_cobro_y_nota_credito_serializan_el_mismo_saldo(self):
        recibo = self._recibos(Decimal("75"))[0]

        def operar(index):
            if index == 0:
                valor = aplicar_cobro(
                    context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente="cobro-vs-nota"),
                    recibo_id=recibo.pk,
                    cuenta_id=self.cuenta.pk,
                    monto=Decimal("75"),
                ).pk
            else:
                valor = emitir_nota_venta(
                    context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente="nota-vs-cobro"),
                    tipo="CREDITO",
                    factura_id=self.factura.pk,
                    motivo="Concurrencia sintética",
                    monto=Decimal("50"),
                ).pk
            return "ok", valor

        resultados = self._parallel(operar)
        self._assert_no_technical_errors(resultados)
        self.assertEqual(sorted(tipo for tipo, _ in resultados), ["business", "ok"])
        self.cuenta.refresh_from_db()
        self.assertIn(self.cuenta.saldo, {Decimal("25"), Decimal("50")})
        operaciones = AplicacionCobro.objects.filter(cuenta=self.cuenta).count() + NotaCreditoVenta.objects.filter(factura=self.factura).count()
        self.assertEqual(operaciones, 1)

    def test_cobro_y_cancelacion_historica_no_pierden_movimientos(self):
        factura = self._factura_historica(5)
        cuenta, _ = crear_cxc_factura_historica(factura_id=factura.pk, usuario=self.user)
        recibo = self._recibos(Decimal("75"))[0]

        def operar(index):
            if index == 0:
                valor = aplicar_cobro(
                    context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente="cobro-vs-cancelacion"),
                    recibo_id=recibo.pk,
                    cuenta_id=cuenta.pk,
                    monto=Decimal("75"),
                ).pk
            else:
                valor = cancelar_cxc_factura_historica(factura_id=factura.pk, usuario=self.user).pk
            return "ok", valor

        resultados = self._parallel(operar)
        self._assert_no_technical_errors(resultados)
        self.assertEqual(sorted(tipo for tipo, _ in resultados), ["business", "ok"])
        cuenta.refresh_from_db()
        if cuenta.estado == "CANCELADA":
            self.assertEqual((cuenta.saldo, AplicacionCobro.objects.filter(cuenta=cuenta).count()), (Decimal("0"), 0))
        else:
            self.assertEqual((cuenta.saldo, AplicacionCobro.objects.filter(cuenta=cuenta).count()), (Decimal("25"), 1))
