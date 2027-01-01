from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.factoring_settlement import (
    calcular_cuadre_factoring,
    cerrar_factoring,
    confirmar_condiciones_liquidacion,
    reabrir_factoring,
    registrar_movimiento_factoring,
    revertir_movimiento_factoring,
)
from comercial.application.o2c_full import solicitar_factoring
from comercial.models import (
    CierreFactoring,
    CesionFactoring,
    Cliente,
    CuentaPorCobrar,
    FacturaVenta,
    MovimientoCxC,
    MovimientoFactoring,
    ReciboCobro,
)
from conduces.models import Empresa
from core.application.operation_context import OperationContext
from core.domain.exceptions import CrossCompanyViolation


class FactoringSettlementTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(
            "factoring-settlement", "factoring@example.invalid", "x"
        )
        cls.empresa = Empresa.objects.create(usuario=cls.user, nombre="Factoring Local")
        cls.other = Empresa.objects.create(nombre="Otro tenant")
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        cls.moneda = MonedaEmpresa.objects.create(
            empresa=cls.empresa, moneda=moneda, es_base=True
        )
        cls.other_moneda = MonedaEmpresa.objects.create(
            empresa=cls.other, moneda=moneda, es_base=True
        )
        cls.cliente = Cliente.objects.create(
            empresa=cls.empresa,
            codigo="FACT-CLI",
            tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente sintético",
            rnc_cedula="101010101",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=cls.moneda,
            creado_por=cls.user,
        )
        cls.other_client = Cliente.objects.create(
            empresa=cls.other,
            codigo="FACT-OTRO",
            tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente otro tenant",
            rnc_cedula="202020202",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=cls.other_moneda,
            creado_por=cls.user,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def context(self, key, empresa=None):
        return OperationContext(
            empresa=empresa or self.empresa,
            usuario=self.user,
            clave_idempotente=key,
        )

    def account(self, *, number="F-100", total="100000", saldo=None, empresa=None):
        empresa = empresa or self.empresa
        client = self.cliente if empresa == self.empresa else self.other_client
        currency = self.moneda if empresa == self.empresa else self.other_moneda
        factura = FacturaVenta.objects.create(
            empresa=empresa,
            numero=number,
            cliente=client,
            moneda=currency,
            fecha=timezone.localdate(),
            vence_el=timezone.localdate() + timedelta(days=30),
            estado="EMITIDA",
            total=Decimal(total),
            creado_por=self.user,
        )
        cuenta = CuentaPorCobrar.objects.create(
            empresa=empresa,
            factura=factura,
            cliente=client,
            moneda=currency,
            fecha_emision=factura.fecha,
            fecha_vencimiento=factura.vence_el,
            monto_original=Decimal(total),
            saldo=Decimal(saldo if saldo is not None else total),
            creado_por=self.user,
        )
        return factura, cuenta

    def assignment(self, *, total="100000", saldo="88000", cedido="88000", reserve="10000"):
        factura, cuenta = self.account(total=total, saldo=saldo)
        cesion = solicitar_factoring(
            context=self.context("crear-cesion"),
            cuenta_id=cuenta.pk,
            factor="Factor sintético",
            monto=Decimal(cedido),
            modalidad_anticipo="MONTO_FIJO",
            monto_anticipo=Decimal("60000") if Decimal(cedido) >= 60000 else Decimal(cedido),
            referencia_contrato="CONTRATO-1",
        )
        cesion.retencion = Decimal(reserve)
        cesion.save(update_fields=["retencion"])
        return factura, cuenta, cesion

    def movement(self, cesion, key, tipo, monto, **kwargs):
        kwargs.setdefault("referencia", f"REF-{key}")
        return registrar_movimiento_factoring(
            context=self.context(key),
            cesion_id=cesion.pk,
            tipo=tipo,
            monto=Decimal(monto),
            **kwargs,
        )

    def terms(self, cesion, key="terminos", **kwargs):
        defaults = {
            "modalidad_comision": "PORCENTAJE",
            "base_comision": Decimal(cesion.monto_cedido),
            "tasa_comision": Decimal("3"),
            "otras_deducciones_finales": Decimal("0"),
            "referencia": "LIQUIDACION-FINAL",
        }
        defaults.update(kwargs)
        return confirmar_condiciones_liquidacion(
            context=self.context(key), cesion_id=cesion.pk, **defaults
        )

    def ready_assignment(self):
        factura, cuenta, cesion = self.assignment()
        self.movement(
            cesion,
            "deposito-anticipo",
            "DEPOSITO",
            "60000",
            monto_anticipo=Decimal("60000"),
            monto_remanente=Decimal("0"),
            monto_reserva=Decimal("0"),
        )
        self.movement(cesion, "pago-estado", "PAGO_ESTADO", "88000")
        self.terms(cesion)
        self.movement(cesion, "liberar-reserva", "LIBERACION_RESERVA", "10000")
        self.movement(
            cesion,
            "deposito-final",
            "DEPOSITO",
            "25360",
            monto_anticipo=Decimal("0"),
            monto_remanente=Decimal("15360"),
            monto_reserva=Decimal("10000"),
        )
        cesion.refresh_from_db()
        return factura, cuenta, cesion

    def test_pr2_05_pago_estado_con_tasa_documentada(self):
        from .models import AplicacionCobro
        from .financial_forms import FactoringMovementForm

        usd = Moneda.objects.create(codigo="USD", nombre="Dólar", simbolo="USD")
        self.moneda = MonedaEmpresa.objects.create(empresa=self.empresa, moneda=usd, es_base=False)
        factura, cuenta, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        factura.tasa_cambio = Decimal("57")
        factura.save(update_fields=["tasa_cambio"])
        self.movement(cesion, "deposito", "DEPOSITO", "800")
        pago = (cesion, "pago-usd", "PAGO_ESTADO", "800")
        campo = FactoringMovementForm().fields["tasa_cambio"]
        self.assertEqual(campo.clean("58.25"), Decimal("58.25"))
        before = ReciboCobro.objects.count()
        for tasa in (None, "0", "-1", "NaN", "0.1234567"):
            with self.subTest(tasa=tasa), self.assertRaises(ValidationError):
                self.movement(*pago, **({} if tasa is None else {"tasa_cambio": tasa}))
        cuenta.refresh_from_db()
        self.assertEqual(cuenta.saldo, 800)
        self.assertEqual(ReciboCobro.objects.count(), before)
        mov = self.movement(*pago, tasa_cambio="58.25")
        self.assertEqual(self.movement(*pago, tasa_cambio="58.2500").pk, mov.pk)
        with self.assertRaises(ValidationError):
            self.movement(*pago, tasa_cambio="59")
        self.assertEqual(self.movement(*pago, tasa_cambio="58.25").pk, mov.pk)
        cuenta.refresh_from_db()
        self.assertEqual(cuenta.saldo, 0)
        self.assertEqual(ReciboCobro.objects.count(), before + 1)
        recibo = mov.recibo_cobro
        self.assertEqual((recibo.moneda, recibo.monto, recibo.tasa_cambio), (self.moneda, 800, Decimal("58.25")))
        aplicacion = AplicacionCobro.objects.get(recibo=recibo, cuenta=cuenta)
        self.assertEqual(aplicacion.diferencia_cambiaria, Decimal("1000"))
        factura.refresh_from_db()
        self.assertEqual((factura.total, factura.tasa_cambio), (1000, 57))
        self.assertEqual(calcular_cuadre_factoring(cesion).saldo_deudor_cedido, 0)

    def test_f04_registro_sin_soporte_no_se_usa_como_fecha_del_ultimo_deposito(self):
        from datetime import date
        from django.template.loader import render_to_string

        from comercial.application.invoice_finance import historial_financiero_cuenta

        _, cuenta, cesion = self.assignment()
        ejemplo = MovimientoFactoring.objects.create(
            cesion=cesion, tipo="DEPOSITO", monto=250, fecha_efectiva=None,
            fecha_tecnica_0017=date(2026, 12, 30),
        )
        # Usar otra instancia para no aprovechar una relación en caché.
        cuenta.refresh_from_db()
        historial, _ = historial_financiero_cuenta(cuenta)
        fila, = (f for f in historial if f["tipo"] == "FACTORING · DEPOSITO")
        self.assertEqual(fila["fecha"], ejemplo.fecha)
        self.assertIsNone(fila["fecha_efectiva"])
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertIsNone(cuadre.ultimo_deposito_en)
        self.assertTrue(any("fecha efectiva" in causa for causa in cuadre.bloqueos))
        for plantilla in ("_financial_history", "_factoring_section"):
            html = render_to_string(
                "comercial/o2c_full/" + plantilla + ".html",
                {"cesion": cesion, "cuenta": cuenta, "historial_financiero": [fila]},
            )
            self.assertIn("Sin acreditar", html)
            self.assertNotIn("<td>30/12/2026</td>", html)
        ejemplo.refresh_from_db()
        self.assertEqual(ejemplo.fecha_tecnica_0017, date(2026, 12, 30))
        self.assertIsNone(ejemplo.fecha_efectiva)

    def test_pago_estatal_completo_no_cierra_con_deposito_insuficiente_y_reserva_cero(self):
        _, _, cesion = self.assignment(
            total="1000", saldo="800", cedido="800", reserve="0"
        )
        self.movement(cesion, "anticipo-incompleto", "DEPOSITO", "500")
        self.movement(cesion, "estado-completo", "PAGO_ESTADO", "800")
        self.terms(
            cesion,
            modalidad_comision="MONTO_FIJO",
            comision_final=Decimal("0"),
            tasa_comision=0,
        )
        cesion.refresh_from_db()
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertEqual(cesion.estado, "PAGADA_ESTADO")
        self.assertEqual(cuadre.saldo_deudor_cedido, Decimal("0"))
        self.assertEqual(cuadre.pendiente_factor, Decimal("300"))
        self.assertFalse(cuadre.listo_para_cerrar)
        self.assertFalse(CierreFactoring.objects.exists())

    def test_recorrido_completo_separa_cliente_factor_y_reserva(self):
        _, cuenta, cesion = self.assignment()
        self.movement(cesion, "anticipo", "DEPOSITO", "60000")
        self.movement(cesion, "estado", "PAGO_ESTADO", "88000")
        self.terms(cesion)
        cesion.refresh_from_db()
        cuenta.refresh_from_db()
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertEqual(cuenta.saldo, Decimal("0"))
        self.assertEqual(cuadre.neto_definitivo, Decimal("85360"))
        self.assertEqual(cuadre.pendiente_factor, Decimal("25360"))
        self.assertIn("depósitos efectivos", " ".join(cuadre.bloqueos))

        self.movement(
            cesion,
            "remanente",
            "DEPOSITO",
            "15360",
            monto_anticipo=0,
            monto_remanente=Decimal("15360"),
            monto_reserva=0,
        )
        self.movement(cesion, "reserva-liberada", "LIBERACION_RESERVA", "10000")
        cesion.refresh_from_db()
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertEqual(cuadre.pendiente_factor, Decimal("10000"))
        self.assertEqual(cuadre.reserva_liberada_pendiente_recibir, Decimal("10000"))

        self.movement(
            cesion,
            "reserva-recibida",
            "DEPOSITO",
            "10000",
            monto_anticipo=0,
            monto_remanente=0,
            monto_reserva=Decimal("10000"),
        )
        cesion.refresh_from_db()
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertEqual(cuadre.diferencia_firmada, Decimal("0"))
        self.assertTrue(cuadre.listo_para_cerrar)

    def test_deposito_final_unico_desglosa_remanente_y_reserva_sin_duplicar(self):
        _, _, cesion = self.ready_assignment()
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertEqual(cuadre.depositos_efectivos, Decimal("85360"))
        self.assertEqual(cuadre.remanente_recibido, Decimal("15360"))
        self.assertEqual(cuadre.reserva_recibida, Decimal("10000"))
        self.assertEqual(
            MovimientoFactoring.objects.filter(cesion=cesion, tipo="DEPOSITO").count(),
            2,
        )

    def test_cierre_explicito_no_crea_nuevos_efectos_financieros(self):
        _, cuenta, cesion = self.ready_assignment()
        antes = (
            MovimientoFactoring.objects.filter(cesion=cesion).count(),
            MovimientoCxC.objects.filter(cuenta=cuenta).count(),
            ReciboCobro.objects.filter(empresa=self.empresa).count(),
        )
        cierre = cerrar_factoring(
            context=self.context("cierre-A"),
            cesion_id=cesion.pk,
            version_esperada=cesion.version_operativa,
        )
        cesion.refresh_from_db()
        despues = (
            MovimientoFactoring.objects.filter(cesion=cesion).count(),
            MovimientoCxC.objects.filter(cuenta=cuenta).count(),
            ReciboCobro.objects.filter(empresa=self.empresa).count(),
        )
        self.assertEqual(antes, despues)
        self.assertEqual(cesion.estado, "LIQUIDADA")
        self.assertEqual(cierre.diferencia_firmada, Decimal("0"))
        self.assertEqual(cierre.ultimo_deposito_en, timezone.localdate())
        self.assertIsNotNone(cierre.cerrado_por)

    def test_cierre_revalida_version_y_es_idempotente(self):
        _, _, cesion = self.ready_assignment()
        version = cesion.version_operativa
        primero = cerrar_factoring(
            context=self.context("cierre-idem"), cesion_id=cesion.pk, version_esperada=version
        )
        segundo = cerrar_factoring(
            context=self.context("cierre-idem"), cesion_id=cesion.pk, version_esperada=version
        )
        self.assertEqual(primero.pk, segundo.pk)
        self.assertEqual(CierreFactoring.objects.filter(cesion=cesion).count(), 1)

    def test_misma_clave_con_contenido_distinto_es_conflicto(self):
        _, _, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        self.movement(cesion, "banco-idem", "DEPOSITO", "100")
        with self.assertRaisesMessage(ValidationError, "otro movimiento"):
            self.movement(cesion, "banco-idem", "DEPOSITO", "101")

    def test_nueva_clave_no_duplica_el_mismo_comprobante_bancario(self):
        _, _, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        fecha = timezone.localdate()
        self.movement(
            cesion, "dep-A", "DEPOSITO", "100", referencia="BANCO-001", fecha_efectiva=fecha
        )
        with self.assertRaisesMessage(ValidationError, "ya fue registrado"):
            self.movement(
                cesion,
                "dep-B",
                "DEPOSITO",
                "100",
                referencia="BANCO-001",
                fecha_efectiva=fecha,
            )

    def test_comision_final_registra_solo_ajuste_sobre_aplicada(self):
        _, _, cesion = self.assignment()
        cesion.comision = Decimal("2640")
        cesion.save(update_fields=["comision"])
        confirmacion = self.terms(
            cesion,
            modalidad_comision="MONTO_FIJO",
            comision_final=Decimal("3080"),
            tasa_comision=0,
        )
        self.assertEqual(confirmacion.comision_final, Decimal("3080"))
        self.assertEqual(confirmacion.ajuste_comision_aplicada, Decimal("440"))
        self.assertEqual(calcular_cuadre_factoring(cesion).neto_definitivo, Decimal("84920"))

    def test_comision_fija_no_se_reconvierte_desde_porcentaje(self):
        _, _, cesion = self.assignment()
        confirmacion = self.terms(
            cesion,
            modalidad_comision="MONTO_FIJO",
            comision_final=Decimal("2200"),
            tasa_comision=Decimal("9.9999"),
        )
        self.assertEqual(confirmacion.comision_final, Decimal("2200"))
        self.assertEqual(calcular_cuadre_factoring(cesion).neto_definitivo, Decimal("85800"))

    def test_sobredeposito_conserva_signo_y_bloquea_cierre(self):
        _, _, cesion = self.assignment()
        self.movement(cesion, "dep-exceso", "DEPOSITO", "86000")
        self.movement(cesion, "estado-exceso", "PAGO_ESTADO", "88000")
        self.terms(cesion)
        self.movement(cesion, "lib-exceso", "LIBERACION_RESERVA", "10000")
        cesion.refresh_from_db()
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertEqual(cuadre.diferencia_firmada, Decimal("-640"))
        self.assertEqual(cuadre.exceso_factor, Decimal("640"))
        self.assertFalse(cuadre.listo_para_cerrar)

    def test_cierre_bloquea_moneda_ausente_o_distinta(self):
        _, _, cesion = self.ready_assignment()
        cesion.moneda = None
        cesion.save(update_fields=["moneda"])
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertFalse(cuadre.listo_para_cerrar)
        self.assertIn("moneda", " ".join(cuadre.bloqueos).lower())

        cesion.moneda = self.other_moneda
        cesion.save(update_fields=["moneda"])
        cuadre = calcular_cuadre_factoring(cesion)
        self.assertFalse(cuadre.listo_para_cerrar)
        self.assertIn("no coincide", " ".join(cuadre.bloqueos).lower())

    def test_reversion_deposito_modifica_recibido_no_borra_historial(self):
        _, _, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        original = self.movement(cesion, "dep-rev", "DEPOSITO", "500")
        reverso = revertir_movimiento_factoring(
            context=self.context("rev-dep"),
            cesion_id=cesion.pk,
            movimiento_id=original.pk,
            motivo="Referencia bancaria equivocada",
        )
        cesion.refresh_from_db()
        self.assertEqual(cesion.neto_recibido, Decimal("0"))
        self.assertEqual(reverso.reverso_de_id, original.pk)
        self.assertEqual(MovimientoFactoring.objects.filter(cesion=cesion).count(), 2)
        with self.assertRaisesMessage(ValidationError, "reversión vinculada"):
            revertir_movimiento_factoring(
                context=self.context("rev-dep-otra"),
                cesion_id=cesion.pk,
                movimiento_id=original.pk,
                motivo="Otro motivo",
            )

    def test_reversion_pago_estado_reabre_saldo_cliente_sin_retirar_deposito(self):
        _, cuenta, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        deposito = self.movement(cesion, "dep-estado", "DEPOSITO", "800")
        pago = self.movement(cesion, "pago-rev", "PAGO_ESTADO", "800")
        revertir_movimiento_factoring(
            context=self.context("rev-estado"),
            cesion_id=cesion.pk,
            movimiento_id=pago.pk,
            motivo="Pago estatal anulado documentalmente",
        )
        cuenta.refresh_from_db()
        cesion.refresh_from_db()
        self.assertEqual(cuenta.saldo, Decimal("800"))
        self.assertEqual(cesion.monto_pagado_estado, Decimal("0"))
        self.assertEqual(cesion.neto_recibido, Decimal("800"))
        self.assertFalse(hasattr(deposito, "reversion"))

    def test_reversion_requiere_reabrir_un_cierre_vigente(self):
        _, _, cesion = self.ready_assignment()
        deposito = cesion.movimientos.filter(tipo="DEPOSITO").order_by("-pk").first()
        cerrar_factoring(
            context=self.context("cierre-bloqueo"),
            cesion_id=cesion.pk,
            version_esperada=cesion.version_operativa,
        )
        with self.assertRaisesMessage(ValidationError, "Reabra"):
            revertir_movimiento_factoring(
                context=self.context("rev-cerrado"),
                cesion_id=cesion.pk,
                movimiento_id=deposito.pk,
                motivo="No permitido",
            )

    def test_desembolso_integrado_no_admite_reversion_parcial_desde_factoring(self):
        _, _, cesion = self.assignment(
            total="1000", saldo="800", cedido="800", reserve="0"
        )
        movimiento = MovimientoFactoring.objects.create(
            cesion=cesion,
            tipo="DEPOSITO",
            monto=Decimal("500"),
            fecha_efectiva=timezone.localdate(),
            referencia="BANCO-INTEGRADO",
            clave_idempotencia=f"desembolso:{cesion.pk}",
            creado_por=self.user,
            moneda=cesion.moneda,
            monto_anticipo=Decimal("500"),
        )
        cesion.neto_recibido = Decimal("500")
        cesion.save(update_fields=["neto_recibido"])

        with self.assertRaisesMessage(ValidationError, "reversión financiera integral"):
            revertir_movimiento_factoring(
                context=self.context("revertir-desembolso-integrado"),
                cesion_id=cesion.pk,
                movimiento_id=movimiento.pk,
                motivo="No debe quedar contabilidad sin reverso",
            )

        cesion.refresh_from_db()
        self.assertEqual(cesion.neto_recibido, Decimal("500"))
        self.assertFalse(MovimientoFactoring.objects.filter(reverso_de=movimiento).exists())

    def test_cierre_reapertura_nuevo_cierre_y_reenvio_antiguo_no_reabre_actual(self):
        _, _, cesion = self.ready_assignment()
        cierre_a = cerrar_factoring(
            context=self.context("cerrar-A"),
            cesion_id=cesion.pk,
            version_esperada=cesion.version_operativa,
        )
        reabrir_factoring(
            context=self.context("reabrir-A"),
            cesion_id=cesion.pk,
            cierre_id=cierre_a.pk,
            motivo="Corrección controlada",
        )
        cesion.refresh_from_db()
        cierre_b = cerrar_factoring(
            context=self.context("cerrar-B"),
            cesion_id=cesion.pk,
            version_esperada=cesion.version_operativa,
        )
        replay = reabrir_factoring(
            context=self.context("reabrir-A"),
            cesion_id=cesion.pk,
            cierre_id=cierre_a.pk,
            motivo="Corrección controlada",
        )
        cesion.refresh_from_db()
        cierre_b.refresh_from_db()
        self.assertEqual(replay.pk, cierre_a.pk)
        self.assertEqual((cesion.estado, cierre_b.estado), ("LIQUIDADA", "VIGENTE"))

    def test_liquidada_historica_se_conserva_y_reabre_sin_inventar_dinero(self):
        _, _, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        cesion.estado = "LIQUIDADA"
        cesion.monto_pagado_estado = Decimal("800")
        cesion.neto_recibido = Decimal("500")
        cesion.liquidado_en = timezone.now()
        cesion.save()
        self.assertTrue(calcular_cuadre_factoring(cesion).cierre_historico_en_revision)
        cierre = reabrir_factoring(
            context=self.context("reabrir-historico"),
            cesion_id=cesion.pk,
            motivo="Falta respaldo del remanente",
        )
        cesion.refresh_from_db()
        self.assertTrue(cierre.historico_sin_respaldo)
        self.assertEqual(cierre.estado, "REABIERTO")
        self.assertEqual(cesion.neto_recibido, Decimal("500"))
        self.assertNotEqual(cesion.estado, "LIQUIDADA")

    def test_cesion_parcial_cierra_sin_declarar_cobrada_toda_factura(self):
        factura, cuenta = self.account(total="1000", saldo="1000")
        cesion = solicitar_factoring(
            context=self.context("cesion-parcial"),
            cuenta_id=cuenta.pk,
            factor="Factor parcial",
            monto=Decimal("500"),
            modalidad_anticipo="MONTO_FIJO",
            monto_anticipo=Decimal("500"),
        )
        self.movement(cesion, "dep-parcial", "DEPOSITO", "500")
        self.movement(cesion, "pago-parcial", "PAGO_ESTADO", "500")
        self.terms(
            cesion,
            modalidad_comision="MONTO_FIJO",
            comision_final=Decimal("0"),
            tasa_comision=0,
        )
        cesion.refresh_from_db()
        cierre = cerrar_factoring(
            context=self.context("cierre-parcial"),
            cesion_id=cesion.pk,
            version_esperada=cesion.version_operativa,
        )
        cuenta.refresh_from_db()
        factura.refresh_from_db()
        self.assertEqual(cierre.pago_deudor_aplicado, Decimal("500"))
        self.assertEqual(cuenta.saldo, Decimal("500"))
        self.assertNotEqual(factura.estado, "COBRADA")

    def test_tenant_ajeno_no_puede_operar_la_cesion(self):
        _, _, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        with self.assertRaises(CrossCompanyViolation):
            registrar_movimiento_factoring(
                context=self.context("cross", empresa=self.other),
                cesion_id=cesion.pk,
                tipo="DEPOSITO",
                monto=Decimal("100"),
                referencia="ATAQUE",
            )

    def test_endpoints_de_estado_rechazan_get(self):
        _, _, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        for name in (
            "factoring_confirmar_liquidacion",
            "factoring_cerrar",
            "factoring_reabrir",
            "factoring_revertir_movimiento",
        ):
            self.assertEqual(
                self.client.get(reverse(f"comercial:{name}", args=[cesion.pk])).status_code,
                405,
            )

    def test_consulta_no_genera_efectos_financieros(self):
        factura, cuenta, cesion = self.assignment(total="1000", saldo="800", cedido="800", reserve="0")
        before = (
            cuenta.movimientos.count(),
            cuenta.aplicaciones.count(),
            cesion.movimientos.count(),
            cesion.cierres.count(),
        )
        self.assertEqual(
            self.client.get(reverse("comercial:cxc_detalle", args=[cuenta.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("comercial:factura_financiera", args=[factura.pk])).status_code,
            200,
        )
        after = (
            cuenta.movimientos.count(),
            cuenta.aplicaciones.count(),
            cesion.movimientos.count(),
            cesion.cierres.count(),
        )
        self.assertEqual(before, after)
