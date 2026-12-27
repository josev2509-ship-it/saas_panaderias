"""Cruces 08-A.1 sobre el motor contable real, sin sustituir compensaciones ni saldos."""
from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from comercial import test_factoring_settlement as factoring
from comercial.application.factoring_settlement import cerrar_factoring, reabrir_factoring
from comercial.application.invoice_finance import resumen_financiero_cuenta
from comercial.application.o2c_full import aplicar_cobro, registrar_cobro
from comercial.models import Cliente, MovimientoCxC
from contabilidad.models import CompensacionP2P, MovimientoCxP
from core.application.operation_context import OperationContext
from core.domain.exceptions import CrossCompanyViolation

from . import test_cartera_08a as cartera
from .application.settlements import revertir_compensacion
from .application.umpi import (
    aplicar_aplicacion_umpi, proponer_aplicacion_umpi, revertir_linea_umpi,
)


class ContinuidadFinancieraTest(TestCase):
    def setUp(self):
        cartera.escenario(self)
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="comercial",
            codename__in=("gestionar_factoring_o2c", "registrar_cobro", "view_cuentaporcobrar"),
        ))
        self.user = User.objects.get(pk=self.user.pk)
        self.venta = factoring.FactoringSettlementTest("runTest")
        self.venta.user, self.venta.empresa, self.venta.moneda = self.user, self.empresa, self.moneda
        self.venta.cliente = Cliente.objects.create(
            empresa=self.empresa, codigo="VIS-08", tipo_cliente="CLIENTE_PRIVADO",
            nombre_comercial="Cliente sintético", moneda_comercial=self.moneda, creado_por=self.user,
        )
        self.b = cartera.factura(self.ctx, self.proveedor, self.moneda, "CP-101", "8000")
        _, self.destino = self.venta.account(number="FV-08")

    def propuesta(self):
        return proponer_aplicacion_umpi(
            context=self.ctx, proveedor_id=self.proveedor.pk, cuenta_cobrar_id=self.destino.pk,
            moneda_id=self.moneda.pk, referencia="LIQ-SIM-08", fecha_documento=timezone.localdate(),
            clave_idempotencia="local-sintetico", soporte_referencia="EXP-SIM-81",
            lineas=[
                {"cuenta_pagar_id": self.account.pk, "monto": "7000"},
                {"cuenta_pagar_id": self.b.pk, "monto": "5000"},
            ],
        )

    def saldos(self):
        for cuenta in (self.account, self.b, self.destino):
            cuenta.refresh_from_db()
        return self.account.saldo, self.b.saldo, self.destino.saldo

    def test_compensacion_con_asiento_reversion_y_consultas_sin_duplicidad(self):
        lote = self.propuesta()
        self.assertEqual(self.saldos(), (10000, 8000, 100000))
        for _ in range(2):
            aplicar_aplicacion_umpi(context=self.ctx, aplicacion_id=lote.pk)
        self.assertEqual(self.saldos(), (3000, 3000, 88000))
        self.assertEqual(lote.lineas.filter(compensacion__asiento_id__isnull=False).count(), 2)
        recibo = registrar_cobro(
            context=self.venta.context("posterior"), cliente=self.venta.cliente, moneda=self.moneda,
            monto=10000, metodo="EFECTIVO",
        )
        aplicar_cobro(context=self.ctx, recibo_id=recibo.pk, cuenta_id=self.destino.pk, monto=10000)
        self.assertEqual(self.saldos(), (3000, 3000, 78000))
        linea = lote.lineas.get(cuenta_pagar=self.b)
        with self.assertRaisesMessage(ValidationError, "lote UMPI"):
            revertir_compensacion(context=self.ctx, compensacion_id=linea.compensacion_id, motivo="Evitar atajo")
        for _ in range(2):
            revertir_linea_umpi(context=self.ctx, linea_id=linea.pk, motivo="Diferencia comprobada")
        self.assertEqual(self.saldos(), (3000, 8000, 83000))
        resumen = resumen_financiero_cuenta(self.destino)
        self.assertEqual((resumen.compensaciones_aplicadas, resumen.cobros_aplicados, resumen.saldo_cxc),
                         (7000, 10000, 83000))

        def huella():
            return (self.saldos(), MovimientoCxC.objects.count(), MovimientoCxP.objects.count(),
                    CompensacionP2P.objects.count(), cartera.huella())

        previa = huella()
        for view, key in (
            ("compras:detalle", self.proveedor.pk), ("comercial:cxc_detalle", self.destino.pk),
            ("compras:umpi_detalle", lote.pk),
        ):
            self.assertContains(self.client.get(reverse(view, args=[key])), lote.referencia)
        for cuenta in (self.account, self.b):
            self.assertContains(self.client.get(cartera.detail(cuenta)), lote.referencia)
        self.assertEqual(huella(), previa)

    def test_lectura_get_no_aplica_y_post_sin_permiso_no_revierte(self):
        lote = self.propuesta()
        self.client.force_login(self.user)
        url = reverse("compras:umpi_aplicar", args=[lote.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.saldos(), (10000, 8000, 100000))
        self.assertEqual(self.client.post(url).status_code, 302)
        self.user.user_permissions.remove(Permission.objects.get(codename="revertir_compensacion_p2p"))
        self.client.force_login(User.objects.get(pk=self.user.pk))
        url = reverse("compras:umpi_linea_revertir", args=[lote.lineas.first().pk])
        self.assertEqual(self.client.post(url, {"motivo": "Sin permiso"}).status_code, 403)
        self.assertEqual(self.saldos(), (3000, 3000, 88000))

    def test_no_se_ejecuta_un_lote_inconsistente_ni_uno_anulado(self):
        from .application.umpi import anular_propuesta_umpi

        lote = self.propuesta()
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("compras:umpi_detalle", args=[lote.pk])), "Aplicar grupo")
        lote.total_propuesto = 11000
        lote.save(update_fields=["total_propuesto"])
        with self.assertRaisesMessage(ValidationError, "importe de las líneas"):
            aplicar_aplicacion_umpi(context=self.ctx, aplicacion_id=lote.pk)
        for _ in range(2):
            anular_propuesta_umpi(context=self.ctx, aplicacion_id=lote.pk, motivo="Error en propuesta")
        with self.assertRaises(ValidationError):
            aplicar_aplicacion_umpi(context=self.ctx, aplicacion_id=lote.pk)
        self.assertEqual(self.saldos(), (10000, 8000, 100000))
        self.assertFalse(CompensacionP2P.objects.exists())

    def test_no_permite_sustituir_factura_ni_cruzar_propuestas(self):
        lote = self.propuesta()
        lote.lineas.filter(cuenta_pagar=self.b).update(factura_proveedor=self.account.factura)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("compras:umpi_detalle", args=[lote.pk])).status_code, 404)
        with self.assertRaises(ValidationError):
            aplicar_aplicacion_umpi(context=self.ctx, aplicacion_id=lote.pk)
        self.assertEqual(self.saldos(), (10000, 8000, 100000))
        self.assertFalse(CompensacionP2P.objects.exists())

    def test_sin_permiso_no_se_aplica_ni_se_puede_forzar_empresa(self):
        lote = self.propuesta()
        actor = User.objects.create_user("sin-permisos")
        self.client.force_login(actor)
        url = reverse("compras:umpi_aplicar", args=[lote.pk])
        self.assertEqual(self.client.post(url, {"empresa": self.empresa.pk}).status_code, 403)
        contexto = OperationContext(empresa=self.empresa, usuario=actor)
        with self.assertRaises(PermissionDenied):
            aplicar_aplicacion_umpi(context=contexto, aplicacion_id=lote.pk)
        actor.user_permissions.add(Permission.objects.get(codename="aplicar_compensacion_p2p"))
        contexto = OperationContext(empresa=self.empresa, usuario=User.objects.get(pk=actor.pk))
        with self.assertRaises(CrossCompanyViolation):
            aplicar_aplicacion_umpi(context=contexto, aplicacion_id=lote.pk)
        self.assertEqual(self.saldos(), (10000, 8000, 100000))

    def test_una_cesion_posterior_bloquea_reverso_sin_cambiar_saldos(self):
        from comercial.application.o2c_full import solicitar_factoring

        lote = aplicar_aplicacion_umpi(context=self.ctx, aplicacion_id=self.propuesta().pk)
        solicitar_factoring(
            context=self.venta.context("ceder"), cuenta_id=self.destino.pk, factor="Simulado",
            monto=88000, modalidad_anticipo="MONTO_FIJO", monto_anticipo=20000,
        )
        with self.assertRaisesMessage(ValidationError, "factor"):
            revertir_linea_umpi(context=self.ctx, linea_id=lote.lineas.first().pk, motivo="Objetada")
        self.assertEqual(self.saldos(), (3000, 3000, 88000))
        self.assertEqual(lote.lineas.filter(estado="APLICADA").count(), 2)

    def test_cesion_con_cliente_incompatible_no_admite_movimientos(self):
        from comercial.application.factoring_settlement import registrar_movimiento_factoring
        from conduces.models import Empresa

        _, _, cesion = self.venta.assignment()
        ajena = Empresa.objects.create(nombre="Comercial ajena sintética")
        cliente = Cliente.objects.create(
            empresa=ajena, codigo="OTRO", tipo_cliente="CLIENTE_PRIVADO",
            nombre_comercial="Fuera del contexto", creado_por=self.user,
        )
        cesion.cuenta.cliente = cliente
        cesion.cuenta.save(update_fields=["cliente"])
        with self.assertRaises(CrossCompanyViolation):
            registrar_movimiento_factoring(
                context=self.venta.context("no-registrar"), cesion_id=cesion.pk, tipo="DEPOSITO", monto=1,
            )
        self.assertFalse(cesion.movimientos.exists())

    def test_confirmacion_no_delega_cierre_ni_reapertura(self):
        _, _, cesion = self.venta.ready_assignment()
        ctx = self.venta.context("cierre")
        with self.assertRaises(PermissionDenied):
            cerrar_factoring(context=ctx, cesion_id=cesion.pk, version_esperada=cesion.version_operativa)
        self.user.user_permissions.add(Permission.objects.get(codename="cerrar_factoring_o2c"))
        ctx = OperationContext(empresa=self.empresa, usuario=User.objects.get(pk=self.user.pk), clave_idempotente="cierre")
        cierre = cerrar_factoring(context=ctx, cesion_id=cesion.pk, version_esperada=cesion.version_operativa)
        with self.assertRaises(PermissionDenied):
            reabrir_factoring(context=ctx, cesion_id=cesion.pk, cierre_id=cierre.pk, motivo="Revisión")
        self.assertEqual(cesion.cierres.filter(estado="VIGENTE").count(), 1)
