from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.invoice_finance import (
    resumen_factoring,
    resumen_financiero_cuenta,
)
from comercial.application.legacy_cxc import crear_cxc_factura_historica
from comercial.application.o2c_full import (
    aplicar_cobro,
    emitir_nota_venta,
    registrar_cobro,
    registrar_movimiento_factoring,
    solicitar_factoring,
)
from comercial.models import (
    CesionFactoring,
    Cliente,
    CuentaPorCobrar,
    FacturaVenta,
    MovimientoFactoring,
)
from conduces.models import (
    ComprobanteFiscal,
    Empresa,
    EmpresaSaaS,
    Factura,
    PerfilUsuario,
)
from core.application.operation_context import OperationContext


class FinancialSheetAdvanceTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(
            "sheet-owner", "sheet@example.invalid", "x"
        )
        cls.other_user = User.objects.create_superuser(
            "sheet-other", "sheet-other@example.invalid", "x"
        )
        cls.empresa = Empresa.objects.create(usuario=cls.user, nombre="Ficha financiera")
        cls.other = Empresa.objects.create(usuario=cls.other_user, nombre="Otro tenant")
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        cls.moneda = MonedaEmpresa.objects.create(
            empresa=cls.empresa, moneda=moneda, es_base=True
        )
        cls.other_moneda = MonedaEmpresa.objects.create(
            empresa=cls.other, moneda=moneda, es_base=True
        )
        cls.cliente = Cliente.objects.create(
            empresa=cls.empresa,
            codigo="SHEET-1",
            tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente ficha",
            rnc_cedula="101000001",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=cls.moneda,
            creado_por=cls.user,
        )
        cls.other_cliente = Cliente.objects.create(
            empresa=cls.other,
            codigo="SHEET-2",
            tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente otro",
            rnc_cedula="101000002",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=cls.other_moneda,
            creado_por=cls.other_user,
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.context = OperationContext(
            empresa=self.empresa,
            usuario=self.user,
            clave_idempotente=self._testMethodName,
        )

    def o2c(self, numero="O2C-SHEET", total="1000", *, empresa=None, cliente=None, moneda=None, pk=None):
        empresa = empresa or self.empresa
        cliente = cliente or self.cliente
        moneda = moneda or self.moneda
        hoy = timezone.localdate()
        factura = FacturaVenta.objects.create(
            pk=pk,
            empresa=empresa,
            numero=numero,
            cliente=cliente,
            moneda=moneda,
            fecha=hoy,
            vence_el=hoy + timedelta(days=30),
            estado="EMITIDA",
            subtotal=total,
            total=total,
            creado_por=self.user,
        )
        cuenta = CuentaPorCobrar.objects.create(
            empresa=empresa,
            factura=factura,
            cliente=cliente,
            moneda=moneda,
            fecha_emision=hoy,
            fecha_vencimiento=factura.vence_el,
            monto_original=total,
            saldo=total,
            creado_por=self.user,
        )
        return factura, cuenta

    def historica(self, numero="B1500000501", total="1000", *, pk=None):
        hoy = timezone.localdate()
        comprobante = ComprobanteFiscal.objects.create(
            empresa=self.empresa,
            tipo="B15",
            ncf=numero,
            fecha_validez=hoy + timedelta(days=30),
            usado=True,
        )
        factura = Factura.objects.create(
            pk=pk,
            empresa=self.empresa,
            comprobante=comprobante,
            cliente_nombre=self.cliente.nombre_comercial,
            cliente_rnc="101000001",
            fecha_factura=hoy,
            fecha_inicio=hoy,
            fecha_fin=hoy,
            total=total,
            estado="emitida",
        )
        cuenta, creada = crear_cxc_factura_historica(
            factura_id=factura.pk, usuario=self.user
        )
        self.assertTrue(creada)
        return factura, cuenta

    def test_ficha_o2c_separa_notas_cobros_compensaciones_y_saldo(self):
        factura, cuenta = self.o2c()
        emitir_nota_venta(
            context=self.context,
            tipo="CREDITO",
            factura_id=factura.pk,
            motivo="Crédito vigente",
            monto=Decimal("100"),
        )
        emitir_nota_venta(
            context=self.context,
            tipo="DEBITO",
            factura_id=factura.pk,
            motivo="Débito vigente",
            monto=Decimal("25"),
        )
        for clave, metodo, monto in (
            ("cobro-directo", "TRANSFERENCIA", "200"),
            ("compensacion", "COMPENSACION", "50"),
        ):
            contexto = OperationContext(
                empresa=self.empresa, usuario=self.user, clave_idempotente=clave
            )
            recibo = registrar_cobro(
                context=contexto,
                cliente=self.cliente,
                moneda=self.moneda,
                monto=Decimal(monto),
                metodo=metodo,
            )
            aplicar_cobro(
                context=contexto,
                recibo_id=recibo.pk,
                cuenta_id=cuenta.pk,
                monto=Decimal(monto),
            )
        cuenta.refresh_from_db()
        resumen = resumen_financiero_cuenta(cuenta)
        self.assertEqual(
            (
                resumen.importe_original,
                resumen.notas_credito,
                resumen.notas_debito,
                resumen.importe_ajustado,
                resumen.cobros_aplicados,
                resumen.compensaciones_aplicadas,
                resumen.otros_ajustes,
                resumen.saldo_cxc,
            ),
            tuple(map(Decimal, ("1000", "100", "25", "925", "200", "50", "0", "675"))),
        )

    def test_ficha_historica_usa_el_mismo_resumen_sin_confundir_origen(self):
        factura, cuenta = self.historica()
        resumen = resumen_financiero_cuenta(cuenta)
        self.assertEqual(resumen.origen, "TRADICIONAL")
        self.assertEqual(resumen.importe_original, Decimal("1000"))
        self.assertEqual(resumen.importe_ajustado, Decimal("1000"))
        self.assertEqual(cuenta.documento, factura)
        respuesta = self.client.get(reverse("comercial:cxc_detalle", args=[cuenta.pk]))
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.context["resumen"], resumen)

    def test_pk_documental_coincidente_conserva_cada_origen(self):
        factura_o2c, cuenta_o2c = self.o2c(numero="O2C-PK", pk=7001)
        factura_historica, cuenta_historica = self.historica(
            numero="B1500007001", pk=7001
        )
        self.assertEqual(factura_o2c.pk, factura_historica.pk)

        detalle_o2c = self.client.get(
            reverse("comercial:cxc_detalle", args=[cuenta_o2c.pk])
        )
        detalle_historico = self.client.get(
            reverse("comercial:cxc_detalle", args=[cuenta_historica.pk])
        )
        financiero_o2c = self.client.get(
            reverse("comercial:factura_financiera", args=[factura_o2c.pk])
        )

        self.assertEqual(detalle_o2c.context["documento"], factura_o2c)
        self.assertEqual(detalle_historico.context["documento"], factura_historica)
        self.assertEqual(financiero_o2c.context["factura"], factura_o2c)
        self.assertEqual(detalle_o2c.context["resumen"].origen, "O2C")
        self.assertEqual(detalle_historico.context["resumen"].origen, "TRADICIONAL")

    def test_usuario_del_tenant_sin_permiso_no_accede_a_ficha(self):
        _, cuenta = self.o2c()
        limitado = User.objects.create_user("sheet-limited", password="x")
        empresa_saas = EmpresaSaaS.objects.create(
            empresa_operativa=self.empresa,
            nombre="Tenant ficha",
            rnc="101000099",
            correo="tenant-sheet@example.invalid",
            requiere_pago=False,
        )
        PerfilUsuario.objects.create(
            user=limitado,
            empresa=empresa_saas,
            rol="consulta",
            activo=True,
        )
        self.client.force_login(limitado)

        self.assertEqual(
            self.client.get(
                reverse("comercial:cxc_detalle", args=[cuenta.pk])
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("comercial:cxc_factoring", args=[cuenta.pk]),
                {
                    "factor": "Factor no autorizado",
                    "monto_cedido": "100",
                    "modalidad_anticipo": "PORCENTAJE",
                    "porcentaje": "50",
                },
            ).status_code,
            403,
        )
        self.assertFalse(CesionFactoring.objects.filter(cuenta=cuenta).exists())

    def test_anticipo_fijo_conserva_importe_y_porcentaje_es_informativo(self):
        _, cuenta = self.o2c(total="100000")
        cesion = solicitar_factoring(
            context=self.context,
            cuenta_id=cuenta.pk,
            factor="Factor fijo",
            monto=Decimal("88000"),
            modalidad_anticipo="MONTO_FIJO",
            monto_anticipo=Decimal("60000.01"),
        )
        self.assertEqual(cesion.base_anticipo, Decimal("88000"))
        self.assertEqual(cesion.monto_anticipo_acordado, Decimal("60000.01"))
        self.assertEqual(cesion.porcentaje_anticipo, Decimal("68.18"))
        self.assertNotEqual(
            (cesion.base_anticipo * cesion.porcentaje_anticipo / Decimal("100")).quantize(
                Decimal("0.01")
            ),
            cesion.monto_anticipo_acordado,
        )

    def test_anticipo_porcentual_usa_base_explicita_y_redondea_una_vez(self):
        _, cuenta = self.o2c(total="100000")
        cesion = solicitar_factoring(
            context=self.context,
            cuenta_id=cuenta.pk,
            factor="Factor porcentual",
            monto=Decimal("88000"),
            modalidad_anticipo="PORCENTAJE",
            porcentaje=Decimal("68.18"),
        )
        self.assertEqual(cesion.base_anticipo, Decimal("88000"))
        self.assertEqual(cesion.monto_anticipo_acordado, Decimal("59998.40"))
        self.assertEqual(cesion.porcentaje_anticipo, Decimal("68.18"))

    def test_formulario_unico_admite_o2c_fijo_e_historico_porcentual(self):
        _, cuenta_o2c = self.o2c(total="100000")
        vista = self.client.get(
            reverse("comercial:cxc_detalle", args=[cuenta_o2c.pk])
        )
        self.assertContains(
            vista, 'data-field="monto_anticipo" hidden style="display:none"'
        )
        respuesta = self.client.post(
            reverse("comercial:factura_factoring", args=[cuenta_o2c.factura_id]),
            {
                "factor": "Factor O2C",
                "monto_cedido": "88000",
                "modalidad_anticipo": "MONTO_FIJO",
                "monto_anticipo": "60000",
                "porcentaje": "99",
                "referencia_contrato": "CES-O2C",
            },
        )
        self.assertEqual(respuesta.status_code, 302)
        cesion_o2c = CesionFactoring.objects.get(cuenta=cuenta_o2c)
        self.assertEqual(cesion_o2c.monto_anticipo_acordado, Decimal("60000"))

        _, cuenta_historica = self.historica(numero="B1500000502", total="90000")
        respuesta = self.client.post(
            reverse("comercial:cxc_factoring", args=[cuenta_historica.pk]),
            {
                "factor": "Factor histórico",
                "monto_cedido": "80000",
                "modalidad_anticipo": "PORCENTAJE",
                "porcentaje": "75",
                "monto_anticipo": "1",
                "referencia_contrato": "CES-HIST",
            },
        )
        self.assertEqual(respuesta.status_code, 302)
        cesion_historica = CesionFactoring.objects.get(cuenta=cuenta_historica)
        self.assertEqual(cesion_historica.monto_anticipo_acordado, Decimal("60000"))

    def test_formulario_invalido_conserva_valores_y_no_crea_cesion(self):
        factura, cuenta = self.o2c()
        respuesta = self.client.post(
            reverse("comercial:factura_factoring", args=[factura.pk]),
            {
                "factor": "Factor escrito",
                "monto_cedido": "1001",
                "modalidad_anticipo": "MONTO_FIJO",
                "monto_anticipo": "700",
            },
        )
        self.assertEqual(respuesta.status_code, 400)
        formulario = respuesta.context["factoring_form"]
        self.assertEqual(formulario["factor"].value(), "Factor escrito")
        self.assertIn("excede", formulario.errors["monto_cedido"][0])
        self.assertContains(
            respuesta,
            'data-field="porcentaje" hidden style="display:none"',
            status_code=400,
        )
        self.assertFalse(CesionFactoring.objects.filter(cuenta=cuenta).exists())

    def test_depositos_del_factor_no_reducen_saldo_del_cliente(self):
        _, cuenta = self.o2c(total="100000")
        cesion = solicitar_factoring(
            context=self.context,
            cuenta_id=cuenta.pk,
            factor="Factor depósitos",
            monto=Decimal("88000"),
            modalidad_anticipo="MONTO_FIJO",
            monto_anticipo=Decimal("60000"),
        )
        for clave, monto in (("deposito-1", "35000"), ("deposito-2", "25000")):
            registrar_movimiento_factoring(
                context=OperationContext(
                    empresa=self.empresa, usuario=self.user, clave_idempotente=clave
                ),
                cesion_id=cesion.pk,
                tipo="DEPOSITO",
                monto=Decimal(monto),
            )
        cuenta.refresh_from_db()
        cesion.refresh_from_db()
        resumen = resumen_factoring(cesion)
        self.assertEqual(cuenta.saldo, Decimal("100000"))
        self.assertEqual(cesion.neto_recibido, Decimal("60000"))
        self.assertEqual(resumen.anticipo_recibido, Decimal("60000"))
        self.assertEqual(resumen.anticipo_pendiente, Decimal("0"))
        self.assertEqual(resumen.depositos_posteriores, Decimal("0"))

    def test_endpoint_de_movimiento_es_idempotente_con_clave_oculta(self):
        _, cuenta = self.o2c()
        cesion = solicitar_factoring(
            context=self.context,
            cuenta_id=cuenta.pk,
            factor="Factor idempotente",
            porcentaje=Decimal("80"),
        )
        datos = {
            "tipo": "DEPOSITO",
            "monto": "100",
            "fecha_efectiva": timezone.localdate().isoformat(),
            "referencia": "BANCO-1",
            "observaciones": "Primer depósito",
            "clave_idempotencia": "movimiento-web-unico",
        }
        url = reverse("comercial:cxc_factoring_movimiento", args=[cuenta.pk])
        self.assertEqual(self.client.post(url, datos).status_code, 302)
        self.assertEqual(self.client.post(url, datos).status_code, 302)
        self.assertEqual(
            MovimientoFactoring.objects.filter(cesion=cesion).count(), 1
        )

    def test_ficha_y_navegacion_no_crean_efectos_financieros(self):
        factura, cuenta = self.o2c()
        antes = (
            Decimal(cuenta.saldo),
            cuenta.movimientos.count(),
            cuenta.aplicaciones.count(),
            CesionFactoring.objects.count(),
        )
        for url in (
            reverse("comercial:o2c_full_lista", args=["cxc"]),
            reverse("comercial:cxc_detalle", args=[cuenta.pk]),
            reverse("comercial:factura_financiera", args=[factura.pk]),
        ):
            self.assertEqual(self.client.get(url).status_code, 200)
        cuenta.refresh_from_db()
        despues = (
            cuenta.saldo,
            cuenta.movimientos.count(),
            cuenta.aplicaciones.count(),
            CesionFactoring.objects.count(),
        )
        self.assertEqual(despues, antes)

    def test_aislamiento_por_empresa_en_detalle_y_post(self):
        otra_factura, otra_cuenta = self.o2c(
            numero="OTRA-EMPRESA",
            empresa=self.other,
            cliente=self.other_cliente,
            moneda=self.other_moneda,
        )
        self.assertEqual(
            self.client.get(reverse("comercial:cxc_detalle", args=[otra_cuenta.pk])).status_code,
            404,
        )
        respuesta = self.client.post(
            reverse("comercial:factura_factoring", args=[otra_factura.pk]),
            {
                "factor": "Ataque",
                "monto_cedido": "100",
                "modalidad_anticipo": "PORCENTAJE",
                "porcentaje": "80",
            },
        )
        self.assertEqual(respuesta.status_code, 404)
        self.assertFalse(CesionFactoring.objects.filter(cuenta=otra_cuenta).exists())

    def test_cesion_liquidada_muestra_advertencia_y_bloquea_movimiento(self):
        factura, cuenta = self.o2c()
        cesion = solicitar_factoring(
            context=self.context,
            cuenta_id=cuenta.pk,
            factor="Factor liquidado",
            porcentaje=Decimal("80"),
        )
        cesion.estado = "LIQUIDADA"
        cesion.save(update_fields=["estado"])
        detalle = self.client.get(reverse("comercial:factura_financiera", args=[factura.pk]))
        self.assertContains(detalle, "cierre durable verificable")
        respuesta = self.client.post(
            reverse("comercial:factura_factoring_movimiento", args=[factura.pk]),
            {
                "tipo": "DEPOSITO",
                "monto": "10",
                "fecha_efectiva": timezone.localdate().isoformat(),
                "referencia": "TARDIO",
                "clave_idempotencia": "liquidada-tardia",
            },
        )
        self.assertEqual(respuesta.status_code, 400)
        self.assertFalse(MovimientoFactoring.objects.filter(cesion=cesion).exists())

    def test_historico_sin_cliente_o_moneda_bloquea_factoring(self):
        hoy = timezone.localdate()
        comprobante = ComprobanteFiscal.objects.create(
            empresa=self.empresa,
            tipo="B15",
            ncf="B1500000599",
            fecha_validez=hoy + timedelta(days=30),
            usado=True,
        )
        factura = Factura.objects.create(
            empresa=self.empresa,
            comprobante=comprobante,
            cliente_nombre="No identificado",
            cliente_rnc="",
            fecha_factura=hoy,
            fecha_inicio=hoy,
            fecha_fin=hoy,
            total="1000",
            estado="emitida",
        )
        cuenta = CuentaPorCobrar.objects.create(
            empresa=self.empresa,
            factura_historica=factura,
            cliente_nombre=factura.cliente_nombre,
            fecha_emision=hoy,
            monto_original="1000",
            saldo="1000",
            creado_por=self.user,
        )
        detalle = self.client.get(reverse("comercial:cxc_detalle", args=[cuenta.pk]))
        self.assertContains(detalle, "Confirme de forma inequívoca")
        self.assertIsNone(detalle.context["factoring_form"])

    def test_catalogo_factor_privado_y_contrato_inmutable(self):
        from django.core.exceptions import ValidationError
        from comercial.models import EntidadFactoring
        from compras.models import Proveedor

        url = reverse("comercial:entidades_factor")
        self.empresa.modulo_compras = True
        self.empresa.save(update_fields=["modulo_compras"])
        material = Proveedor.objects.create(
            empresa=self.empresa, codigo="MAT", tipo_persona="JURIDICA", razon_social="Materiales Norte",
        )
        for nombre, prov in (("Finanzas Norte", material.pk), ("Capital Sur", "")):
            self.assertRedirects(self.client.post(url, {
                "nombre": nombre, "activa": "on", "proveedor": prov,
                "identificacion": "REP-" + nombre[-3:],
            }), url)
        norte, sur = EntidadFactoring.objects.order_by("pk")
        self.assertEqual(norte.proveedor, material)
        self.assertIsNone(sur.proveedor)
        externa = EntidadFactoring.objects.create(empresa=self.other, nombre="Externa")
        editar = reverse("comercial:editar_entidad_factor", args=[norte.pk])
        _, cuenta = self.o2c()
        _, siguiente = self.o2c("DOC-2")
        ficha = reverse("comercial:cxc_detalle", args=[cuenta.pk])
        for nombre in (norte.nombre, sur.nombre):
            self.assertContains(self.client.get(ficha), nombre)
        self.assertNotContains(self.client.get(ficha), externa.nombre)
        with self.assertRaises(ValidationError):
            solicitar_factoring(context=self.context, cuenta_id=cuenta.pk, entidad_factor_id=externa.pk)
        self.assertEqual(self.client.post(
            reverse("comercial:cxc_factoring", args=[cuenta.pk]),
            {"entidad_factor": externa.pk, "monto_cedido": "100", "modalidad_anticipo":"PORCENTAJE"},
        ).status_code, 400)
        acuerdo = solicitar_factoring(
            context=self.context, cuenta_id=cuenta.pk, entidad_factor_id=norte.pk, porcentaje=60,
        )
        antes = resumen_factoring(acuerdo)
        self.assertRedirects(self.client.post(editar, {
            "nombre":"Finanzas renovada", "identificacion":"Otro RNC", "proveedor":material.pk,
        }), url)
        acuerdo.refresh_from_db()
        self.assertEqual((acuerdo.entidad_factor_id, acuerdo.factor, acuerdo.identificacion_factor),
                         (norte.pk, norte.nombre, norte.identificacion))
        self.assertEqual(acuerdo.monto_anticipo_acordado, Decimal("600.00"))
        self.assertEqual(resumen_factoring(acuerdo).depositos_registrados, antes.depositos_registrados)
        self.assertContains(self.client.get(ficha), norte.nombre)
        self.assertNotContains(self.client.get(reverse("comercial:cxc_detalle", args=[siguiente.pk])), "Finanzas renovada")
        with self.assertRaises(ValidationError):
            solicitar_factoring(context=self.context, cuenta_id=siguiente.pk, entidad_factor_id=norte.pk)
        segunda = solicitar_factoring(context=self.context, cuenta_id=siguiente.pk, entidad_factor_id=sur.pk)
        self.assertEqual(segunda.factor, sur.nombre)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(editar).status_code, 404)
        self.assertNotContains(self.client.get(url), sur.nombre)
        self.assertEqual(self.client.post(url, {
            "nombre":"Ataque", "proveedor":material.pk, "activa":"on",
        }).status_code, 400)

    def test_historico_sin_entidad_no_se_enlaza_por_nombre(self):
        from comercial.models import EntidadFactoring
        _, cuenta = self.o2c()
        cesion = solicitar_factoring(context=self.context, cuenta_id=cuenta.pk, factor="Original")
        CesionFactoring.objects.filter(pk=cesion.pk).update(entidad_factor=None)
        self.assertTrue(EntidadFactoring.objects.filter(empresa=self.empresa, nombre="Original").exists())
        vista = self.client.get(reverse("comercial:entidades_factor"))
        self.assertContains(vista, "Históricos sin vínculo")
        cesion.refresh_from_db()
        self.assertIsNone(cesion.entidad_factor_id)
        self.assertEqual(cesion.factor, "Original")
