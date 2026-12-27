from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from auditoria.models import EventoAuditoria
from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.invoice_finance import resumen_financiero_cuenta
from comercial.application.o2c_full import aplicar_cobro, registrar_cobro
from comercial.models import CesionFactoring, Cliente, CuentaPorCobrar, FacturaVenta
from conduces.models import ComprobanteFiscal, Empresa, Factura
from contabilidad.models import (
    AplicacionUMPI,
    CompensacionP2P,
    CuentaPorPagarEnterprise,
    FacturaProveedor,
    LineaAplicacionUMPI,
)
from core.application.operation_context import OperationContext
from compras.application.umpi import (
    aplicar_aplicacion_umpi,
    proponer_aplicacion_umpi,
    revertir_linea_umpi,
)
from compras.models import Proveedor


class AplicacionesUMPITest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser("umpi-owner", "umpi@example.invalid", "x")
        cls.other_user = User.objects.create_superuser(
            "umpi-other", "umpi-other@example.invalid", "x"
        )
        cls.empresa = Empresa.objects.create(
            usuario=cls.user, nombre="Operador UMPI", modulo_compras=True
        )
        cls.other = Empresa.objects.create(
            usuario=cls.other_user, nombre="Otra empresa", modulo_compras=True
        )
        cls.no_perm_user = User.objects.create_user("umpi-no-perm", password="x")
        cls.no_perm_empresa = Empresa.objects.create(
            usuario=cls.no_perm_user, nombre="Sin permisos", modulo_compras=True
        )
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        cls.moneda = MonedaEmpresa.objects.create(
            empresa=cls.empresa, moneda=moneda, es_base=True
        )
        cls.otra_moneda = MonedaEmpresa.objects.create(
            empresa=cls.other, moneda=moneda, es_base=True
        )
        cls.proveedor = Proveedor.objects.create(
            empresa=cls.empresa,
            codigo="UMPI",
            tipo_persona="JURIDICA",
            razon_social="Proveedor UMPI",
            estado="ACTIVO",
            creado_por=cls.user,
        )
        cls.otro_proveedor = Proveedor.objects.create(
            empresa=cls.empresa,
            codigo="OTRO",
            tipo_persona="JURIDICA",
            razon_social="Proveedor distinto",
            estado="ACTIVO",
            creado_por=cls.user,
        )
        cls.cliente = Cliente.objects.create(
            empresa=cls.empresa,
            codigo="CLI-UMPI",
            tipo_cliente="CLIENTE_PRIVADO",
            nombre_comercial="Cliente estatal",
            condicion_pago="CREDITO",
            moneda_comercial=cls.moneda,
            creado_por=cls.user,
        )

    def setUp(self):
        hoy = timezone.localdate()
        self.factura_venta = FacturaVenta.objects.create(
            empresa=self.empresa,
            numero="FV-UMPI-01",
            cliente=self.cliente,
            moneda=self.moneda,
            fecha=hoy,
            vence_el=hoy + timedelta(days=30),
            estado="EMITIDA",
            total=Decimal("100000"),
            creado_por=self.user,
        )
        self.cxc = CuentaPorCobrar.objects.create(
            empresa=self.empresa,
            factura=self.factura_venta,
            cliente=self.cliente,
            moneda=self.moneda,
            fecha_emision=hoy,
            fecha_vencimiento=hoy + timedelta(days=30),
            monto_original=Decimal("100000"),
            saldo=Decimal("100000"),
            creado_por=self.user,
        )
        self.cxp_a = self._cxp("A", "10000")
        self.cxp_b = self._cxp("B", "8000")
        self.context = OperationContext(
            empresa=self.empresa, usuario=self.user, clave_idempotente=self._testMethodName
        )
        self.accounting = patch(
            "contabilidad.api.contabilizar_compensacion_p2p",
            return_value=SimpleNamespace(asiento_id=None),
        )
        self.reversal_accounting = patch(
            "contabilidad.api.revertir_compensacion_p2p", return_value=None
        )
        self.accounting.start()
        self.reversal_accounting.start()
        self.addCleanup(self.accounting.stop)
        self.addCleanup(self.reversal_accounting.stop)

    def _cxp(self, suffix, total, proveedor=None, moneda=None, estado="PENDIENTE"):
        hoy = timezone.localdate()
        proveedor = proveedor or self.proveedor
        moneda = moneda or self.moneda
        factura = FacturaProveedor.objects.create(
            empresa=self.empresa,
            proveedor=proveedor,
            numero=f"UMPI-PG-{suffix}",
            fecha=hoy,
            vence_el=hoy + timedelta(days=30),
            moneda=moneda,
            subtotal=total,
            total=total,
            estado="VALIDADA",
            creado_por=self.user,
        )
        return CuentaPorPagarEnterprise.objects.create(
            empresa=self.empresa,
            factura=factura,
            proveedor=proveedor,
            moneda=moneda,
            monto_original=total,
            saldo=total,
            vence_el=factura.vence_el,
            estado=estado,
            creado_por=self.user,
        )

    def _proponer(self, *, clave="umpi-lote", lineas=None, **overrides):
        datos = {
            "context": self.context,
            "proveedor_id": self.proveedor.pk,
            "cuenta_cobrar_id": self.cxc.pk,
            "moneda_id": self.moneda.pk,
            "referencia": "LIQ-UMPI-001",
            "periodo_referencia": "2026-12",
            "fecha_documento": timezone.localdate(),
            "soporte_referencia": "EXP-001",
            "lineas": lineas or [
                {"cuenta_pagar_id": self.cxp_a.pk, "monto": "7000"},
                {"cuenta_pagar_id": self.cxp_b.pk, "monto": "5000"},
            ],
            "clave_idempotencia": clave,
        }
        datos.update(overrides)
        return proponer_aplicacion_umpi(**datos)

    def test_propuesta_multiple_no_modifica_saldos_ni_crea_compensaciones(self):
        lote = self._proponer()
        self.cxp_a.refresh_from_db(); self.cxp_b.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual(lote.total_propuesto, Decimal("12000"))
        self.assertEqual(lote.lineas.count(), 2)
        self.assertEqual((self.cxp_a.saldo, self.cxp_b.saldo, self.cxc.saldo),
                         (Decimal("10000"), Decimal("8000"), Decimal("100000")))
        self.assertFalse(CompensacionP2P.objects.exists())
        self.assertTrue(EventoAuditoria.objects.filter(object_id=lote.pk).exists())

    def test_aplicacion_atomica_e_idempotente_actualiza_cxp_cxc_y_resumen(self):
        lote = aplicar_aplicacion_umpi(context=self.context, aplicacion_id=self._proponer().pk)
        self.cxp_a.refresh_from_db(); self.cxp_b.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual((self.cxp_a.saldo, self.cxp_b.saldo, self.cxc.saldo),
                         (Decimal("3000"), Decimal("3000"), Decimal("88000")))
        self.assertEqual((lote.estado, lote.total_aplicado), ("APLICADA", Decimal("12000")))
        self.assertEqual(CompensacionP2P.objects.filter(estado="APLICADA").count(), 2)
        repetir = aplicar_aplicacion_umpi(context=self.context, aplicacion_id=lote.pk)
        self.cxc.refresh_from_db()
        self.assertEqual((repetir.pk, self.cxc.saldo), (lote.pk, Decimal("88000")))
        self.assertEqual(resumen_financiero_cuenta(self.cxc).compensaciones_aplicadas,
                         Decimal("12000"))

    def test_reversion_parcial_preserva_cobro_posterior_y_no_reactiva_lote(self):
        lote = aplicar_aplicacion_umpi(context=self.context, aplicacion_id=self._proponer().pk)
        recibo = registrar_cobro(
            context=OperationContext(empresa=self.empresa, usuario=self.user, clave_idempotente="cobro-posterior"),
            cliente=self.cliente, moneda=self.moneda, monto=Decimal("1000"), metodo="EFECTIVO",
        )
        aplicar_cobro(
            context=self.context, recibo_id=recibo.pk, cuenta_id=self.cxc.pk, monto=Decimal("1000")
        )
        linea_b = lote.lineas.get(cuenta_pagar=self.cxp_b)
        revertir_linea_umpi(context=self.context, linea_id=linea_b.pk, motivo="Factura objetada")
        self.cxp_b.refresh_from_db(); self.cxc.refresh_from_db(); lote.refresh_from_db()
        self.assertEqual((self.cxp_b.saldo, self.cxc.saldo, lote.total_aplicado),
                         (Decimal("8000"), Decimal("92000"), Decimal("7000")))
        aplicar_aplicacion_umpi(context=self.context, aplicacion_id=lote.pk)
        self.cxc.refresh_from_db()
        self.assertEqual(self.cxc.saldo, Decimal("92000"))
        self.assertEqual(CompensacionP2P.objects.filter(estado="APLICADA").count(), 1)

    def test_reversion_total_conserva_historial_y_hechos_originales(self):
        lote = aplicar_aplicacion_umpi(context=self.context, aplicacion_id=self._proponer().pk)
        for linea in lote.lineas.order_by("pk"):
            revertir_linea_umpi(context=self.context, linea_id=linea.pk, motivo="Cierre reversible")
        lote.refresh_from_db(); self.cxp_a.refresh_from_db(); self.cxp_b.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual((lote.estado, lote.total_aplicado), ("REVERSADA", Decimal("0")))
        self.assertEqual((self.cxp_a.saldo, self.cxp_b.saldo, self.cxc.saldo),
                         (Decimal("10000"), Decimal("8000"), Decimal("100000")))
        self.assertEqual(CompensacionP2P.objects.filter(estado="REVERSADA").count(), 2)
        self.assertEqual(LineaAplicacionUMPI.objects.filter(estado="REVERSADA").count(), 2)

    def test_misma_clave_con_otro_contenido_es_conflicto(self):
        original = self._proponer(clave="idem-conflicto")
        self.assertEqual(self._proponer(clave="idem-conflicto").pk, original.pk)
        with self.assertRaisesMessage(ValidationError, "otro contenido"):
            self._proponer(
                clave="idem-conflicto",
                lineas=[{"cuenta_pagar_id": self.cxp_a.pk, "monto": "6000"}],
            )

    def test_rechaza_duplicados_importes_invalidos_excesos_y_proveedor_distinto(self):
        casos = [
            ([{"cuenta_pagar_id": self.cxp_a.pk, "monto": "1"},
              {"cuenta_pagar_id": self.cxp_a.pk, "monto": "2"}], "repetirse"),
            ([{"cuenta_pagar_id": self.cxp_a.pk, "monto": "0"}], "mayores que cero"),
            ([{"cuenta_pagar_id": self.cxp_a.pk, "monto": "10001"}], "excede"),
        ]
        for index, (lineas, mensaje) in enumerate(casos):
            with self.subTest(index=index), self.assertRaisesMessage(ValidationError, mensaje):
                self._proponer(clave=f"invalida-{index}", lineas=lineas)
        ajena = self._cxp("OTRA", "100", proveedor=self.otro_proveedor)
        with self.assertRaisesMessage(ValidationError, "proveedor seleccionado"):
            self._proponer(
                clave="proveedor-distinto",
                lineas=[{"cuenta_pagar_id": ajena.pk, "monto": "50"}],
            )

    def test_saldo_cambiado_antes_de_aplicar_rechaza_todo(self):
        lote = self._proponer()
        self.cxp_b.saldo = Decimal("4000")
        self.cxp_b.save(update_fields=["saldo"])
        with self.assertRaisesMessage(ValidationError, "excede el saldo actual"):
            aplicar_aplicacion_umpi(context=self.context, aplicacion_id=lote.pk)
        lote.refresh_from_db(); self.cxp_a.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual((lote.estado, self.cxp_a.saldo, self.cxc.saldo),
                         ("PROPUESTA", Decimal("10000"), Decimal("100000")))
        self.assertFalse(CompensacionP2P.objects.exists())

    def test_documentos_pagados_cancelados_o_proveedor_cambiado_se_bloquean(self):
        lote = self._proponer(clave="cambio-proveedor")
        self.cxp_b.proveedor = self.otro_proveedor
        self.cxp_b.save(update_fields=["proveedor"])
        with self.assertRaisesMessage(ValidationError, "proveedor seleccionado"):
            aplicar_aplicacion_umpi(context=self.context, aplicacion_id=lote.pk)
        self.cxp_b.proveedor = self.proveedor
        self.cxp_b.save(update_fields=["proveedor"])
        self.cxp_b.factura.estado = "ANULADA"
        self.cxp_b.factura.save(update_fields=["estado"])
        with self.assertRaisesMessage(ValidationError, "pagada o anulada"):
            aplicar_aplicacion_umpi(context=self.context, aplicacion_id=lote.pk)
        self.cxp_a.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual((self.cxp_a.saldo, self.cxc.saldo),
                         (Decimal("10000"), Decimal("100000")))

    def test_fallo_intermedio_hace_rollback_del_grupo_completo(self):
        from compras.application import umpi as service

        lote = self._proponer()
        real = service.aplicar_compensacion_aprobada
        llamadas = {"cantidad": 0}

        def fallar_segunda(*args, **kwargs):
            llamadas["cantidad"] += 1
            if llamadas["cantidad"] == 2:
                raise ValidationError("Fallo inyectado")
            return real(*args, **kwargs)

        with patch("compras.application.umpi.aplicar_compensacion_aprobada", side_effect=fallar_segunda):
            with self.assertRaisesMessage(ValidationError, "Fallo inyectado"):
                aplicar_aplicacion_umpi(context=self.context, aplicacion_id=lote.pk)
        lote.refresh_from_db(); self.cxp_a.refresh_from_db(); self.cxp_b.refresh_from_db(); self.cxc.refresh_from_db()
        self.assertEqual((lote.estado, self.cxp_a.saldo, self.cxp_b.saldo, self.cxc.saldo),
                         ("PROPUESTA", Decimal("10000"), Decimal("8000"), Decimal("100000")))
        self.assertFalse(CompensacionP2P.objects.exists())

    def test_factoring_activo_se_documenta_pero_bloquea_transicion_no_soportada(self):
        cesion = CesionFactoring.objects.create(
            empresa=self.empresa,
            numero="FAC-UMPI",
            cuenta=self.cxc,
            factor="Factor",
            porcentaje_anticipo=Decimal("80"),
            monto_cedido=Decimal("100000"),
            saldo_pendiente=Decimal("100000"),
            moneda=self.moneda,
            estado="CEDIDA",
            creado_por=self.user,
        )
        lote = self._proponer(cesion_factoring_id=cesion.pk)
        self.assertEqual(lote.cesion_factoring_id, cesion.pk)
        with self.assertRaisesMessage(ValidationError, "factoring activo"):
            aplicar_aplicacion_umpi(context=self.context, aplicacion_id=lote.pk)
        self.cxc.refresh_from_db()
        self.assertEqual(self.cxc.saldo, Decimal("100000"))

    def test_aislamiento_multiempresa_y_moneda(self):
        with self.assertRaises(ObjectDoesNotExist):
            proponer_aplicacion_umpi(
                context=OperationContext(empresa=self.other, usuario=self.other_user),
                proveedor_id=self.proveedor.pk,
                cuenta_cobrar_id=self.cxc.pk,
                moneda_id=self.otra_moneda.pk,
                referencia="AJENA",
                fecha_documento=timezone.localdate(),
                lineas=[{"cuenta_pagar_id": self.cxp_a.pk, "monto": "1"}],
                clave_idempotencia="ajena",
            )
        usd = Moneda.objects.create(codigo="USD", nombre="Dólar", simbolo="US$")
        usd_empresa = MonedaEmpresa.objects.create(empresa=self.empresa, moneda=usd)
        with self.assertRaisesMessage(ValidationError, "moneda de la CxC"):
            self._proponer(moneda_id=usd_empresa.pk, clave="moneda-distinta")

    def test_get_y_consulta_no_crean_efectos_financieros(self):
        self.client.force_login(self.user)
        antes = (AplicacionUMPI.objects.count(), CompensacionP2P.objects.count(), self.cxc.saldo)
        response = self.client.get(reverse("compras:umpi_crear"), {"cuenta_cobrar": self.cxc.pk})
        self.assertEqual(response.status_code, 200)
        self.cxc.refresh_from_db()
        self.assertEqual((AplicacionUMPI.objects.count(), CompensacionP2P.objects.count(), self.cxc.saldo), antes)

    def test_formulario_web_registra_propuesta_multiple_sin_aplicarla(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("compras:umpi_crear"),
            {
                "proveedor": self.proveedor.pk,
                "cuenta_cobrar": self.cxc.pk,
                "moneda": self.moneda.pk,
                "referencia": "WEB-UMPI",
                "periodo_referencia": "2026-12",
                "fecha_documento": str(timezone.localdate()),
                "soporte_referencia": "SOP-WEB",
                "cesion_factoring": "",
                "clave_idempotencia": "web-umpi-idem",
                "cuenta_pagar_id": [self.cxp_a.pk, self.cxp_b.pk],
                f"monto_{self.cxp_a.pk}": "7000",
                f"monto_{self.cxp_b.pk}": "5000",
            },
        )
        lote = AplicacionUMPI.objects.get(referencia="WEB-UMPI")
        self.assertRedirects(response, reverse("compras:umpi_detalle", args=[lote.pk]))
        self.cxc.refresh_from_db(); self.cxp_a.refresh_from_db(); self.cxp_b.refresh_from_db()
        self.assertEqual((lote.estado, lote.lineas.count()), ("PROPUESTA", 2))
        self.assertEqual((self.cxc.saldo, self.cxp_a.saldo, self.cxp_b.saldo),
                         (Decimal("100000"), Decimal("10000"), Decimal("8000")))

    def test_vistas_exigen_login_y_no_exponen_otro_tenant(self):
        lote = self._proponer()
        self.client.logout()
        self.assertEqual(self.client.get(reverse("compras:umpi_lista")).status_code, 302)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(reverse("compras:umpi_detalle", args=[lote.pk])).status_code, 404)
        self.client.force_login(self.no_perm_user)
        self.assertEqual(self.client.get(reverse("compras:umpi_lista")).status_code, 403)

    def test_ficha_financiera_y_detalle_cxp_muestran_trazabilidad(self):
        lote = self._proponer()
        self.client.force_login(self.user)
        ficha = self.client.get(reverse("comercial:cxc_detalle", args=[self.cxc.pk]))
        compra = self.client.get(reverse("compras:p2p_recurso_detalle", args=["cxp", self.cxp_a.pk]))
        self.assertContains(ficha, lote.referencia)
        self.assertContains(compra, lote.referencia)

    def test_pk_coincidente_entre_factura_o2c_e_historica_no_confunde_origen(self):
        hoy = timezone.localdate()
        comprobante = ComprobanteFiscal.objects.create(
            empresa=self.empresa, tipo="B15", ncf="B1500000999",
            fecha_validez=hoy + timedelta(days=30), usado=True,
        )
        historica = Factura.objects.create(
            pk=self.factura_venta.pk,
            empresa=self.empresa,
            comprobante=comprobante,
            cliente_nombre="Cliente estatal",
            cliente_rnc="40100000000",
            fecha_factura=hoy,
            fecha_inicio=hoy,
            fecha_fin=hoy,
            total=Decimal("50000"),
            estado="emitida",
        )
        cxc_historica = CuentaPorCobrar.objects.create(
            empresa=self.empresa,
            factura_historica=historica,
            cliente=self.cliente,
            moneda=self.moneda,
            fecha_emision=hoy,
            fecha_vencimiento=hoy + timedelta(days=30),
            monto_original=Decimal("50000"),
            saldo=Decimal("50000"),
            creado_por=self.user,
        )
        lote = aplicar_aplicacion_umpi(
            context=self.context, aplicacion_id=self._proponer(clave="origen-explicito").pk
        )
        self.cxc.refresh_from_db(); cxc_historica.refresh_from_db()
        self.assertEqual(lote.cuenta_cobrar_id, self.cxc.pk)
        self.assertEqual((self.cxc.saldo, cxc_historica.saldo),
                         (Decimal("88000"), Decimal("50000")))
