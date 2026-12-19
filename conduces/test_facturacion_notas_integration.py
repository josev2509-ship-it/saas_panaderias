from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse

from catalogos.models import Moneda, MonedaEmpresa
from comercial.models import Cliente, CuentaPorCobrar, DetalleFacturaVenta, FacturaVenta
from .models import ComprobanteFiscal, Empresa, EmpresaSaaS, Factura, PerfilUsuario


class FacturacionNotasIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("facturacion-owner", password="x")
        cls.operator = User.objects.create_user("facturacion-operator", password="x")
        cls.other_user = User.objects.create_user("facturacion-other", password="x")
        cls.empresa = Empresa.objects.create(
            usuario=cls.owner, nombre="JAR PROVISIONES ABINAI, SRL",
            rnc="131000001", modulo_facturacion=True,
        )
        cls.saas = EmpresaSaaS.objects.create(
            nombre=cls.empresa.nombre, correo="jar@example.invalid", activa=True,
            requiere_pago=False, empresa_operativa=cls.empresa,
        )
        PerfilUsuario.objects.create(
            user=cls.owner, empresa=cls.saas, rol="admin_empresa", activo=True,
        )
        PerfilUsuario.objects.create(
            user=cls.operator, empresa=cls.saas, rol="consulta", activo=True,
        )
        cls.other_empresa = Empresa.objects.create(
            usuario=cls.other_user, nombre="OTRO TENANT", modulo_facturacion=True,
        )
        moneda = Moneda.objects.create(codigo="DOP", nombre="Peso", simbolo="RD$")
        cls.moneda = MonedaEmpresa.objects.create(
            empresa=cls.empresa, moneda=moneda, es_base=True,
        )
        cls.moneda_other = MonedaEmpresa.objects.create(
            empresa=cls.other_empresa, moneda=moneda, es_base=True,
        )
        cls.cliente = Cliente.objects.create(
            empresa=cls.empresa, codigo="CLI-JAR", tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="INABIE", rnc_cedula="401505614",
            condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=cls.moneda, creado_por=cls.owner,
        )
        cls.cliente_other = Cliente.objects.create(
            empresa=cls.other_empresa, codigo="CLI-OTRO", tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
            nombre_comercial="Cliente ajeno", condicion_pago=Cliente.CondicionPago.CREDITO,
            moneda_comercial=cls.moneda_other, creado_por=cls.other_user,
        )

    def setUp(self):
        self.factura = self._factura(
            self.empresa, self.cliente, self.moneda, "FV-JAR", "B1500000001", self.owner,
        )
        self.otra_factura = self._factura(
            self.other_empresa, self.cliente_other, self.moneda_other,
            "FV-OTRA", "B1500000099", self.other_user,
        )

    @staticmethod
    def _factura(empresa, cliente, moneda, numero, ncf, user):
        factura = FacturaVenta.objects.create(
            empresa=empresa, numero=numero, cliente=cliente, moneda=moneda,
            fecha=date.today(), vence_el=date.today() + timedelta(days=30), ncf=ncf,
            estado="EMITIDA", subtotal=Decimal("1000"), impuesto=Decimal("180"),
            total=Decimal("1180"), creado_por=user,
        )
        DetalleFacturaVenta.objects.create(
            factura=factura, descripcion="Pan fortificado", cantidad=Decimal("10"),
            precio=Decimal("100"), impuesto=Decimal("180"), total=Decimal("1180"),
        )
        CuentaPorCobrar.objects.create(
            empresa=empresa, factura=factura, cliente=cliente, moneda=moneda,
            fecha_emision=factura.fecha, fecha_vencimiento=factura.vence_el,
            monto_original=factura.total, saldo=factura.total, creado_por=user,
        )
        return factura

    def _perm(self, *codenames):
        self.operator.user_permissions.add(*Permission.objects.filter(codename__in=codenames))

    def test_facturacion_separa_o2c_del_historico_y_respeta_tenant(self):
        self._perm("view_facturaventa", "add_notacreditoventa", "add_notadebitoventa")
        self.client.force_login(self.operator)
        response = self.client.get(reverse("facturacion"))
        self.assertContains(response, "Notas sobre facturas comerciales (O2C)")
        self.assertContains(response, "Facturación histórica por conduces")
        self.assertContains(response, "FV-JAR")
        self.assertNotContains(response, "FV-OTRA")
        self.assertContains(response, f"{reverse('comercial:nota_crear', args=[self.factura.pk])}?tipo=credito")
        self.assertContains(response, f"{reverse('comercial:nota_crear', args=[self.factura.pk])}?tipo=debito")

    def test_acciones_y_url_directa_exigen_permiso_de_nota(self):
        self._perm("view_facturaventa")
        self.client.force_login(self.operator)
        response = self.client.get(reverse("facturacion"))
        self.assertNotContains(response, f"{reverse('comercial:nota_crear', args=[self.factura.pk])}?tipo=credito")
        self.assertEqual(
            self.client.get(reverse("comercial:nota_crear", args=[self.factura.pk]) + "?tipo=credito").status_code,
            403,
        )

    def test_usuario_sin_permisos_comerciales_no_recibe_facturas_o2c(self):
        self.client.force_login(self.operator)
        response = self.client.get(reverse("facturacion"))
        self.assertNotContains(response, "Notas sobre facturas comerciales (O2C)")
        self.assertNotContains(response, "FV-JAR")

    def test_formulario_precarga_datos_fiscales_productos_e_impuestos(self):
        self._perm("add_notacreditoventa")
        self.client.force_login(self.operator)
        response = self.client.get(reverse("comercial:nota_crear", args=[self.factura.pk]) + "?tipo=credito")
        self.assertContains(response, "401505614")
        self.assertContains(response, "B1500000001")
        self.assertContains(response, "Pan fortificado")
        self.assertContains(response, "ITBIS")
        self.assertEqual(response.context["factura"].total, Decimal("1180"))
        self.assertEqual(response.context["factura"].cuenta_cobrar.saldo, Decimal("1180"))

    def test_ncf_de_notas_no_aparece_ni_se_acepta_para_factura_original(self):
        b15 = ComprobanteFiscal.objects.create(
            empresa=self.empresa, tipo="B15", ncf="B1500000100",
            fecha_validez=date.today() + timedelta(days=30),
        )
        for tipo in ("B03", "B04", "E33", "E34"):
            ComprobanteFiscal.objects.create(
                empresa=self.empresa, tipo=tipo, ncf=f"{tipo}00000001",
                fecha_validez=date.today() + timedelta(days=30),
            )
        self.client.force_login(self.owner)
        response = self.client.get(reverse("facturacion"))
        disponibles = list(response.context["comprobantes_disponibles"])
        self.assertEqual([item.pk for item in disponibles], [b15.pk])
        response = self.client.post(reverse("generar_factura"), {
            "fecha_inicio": date.today().isoformat(), "fecha_fin": date.today().isoformat(),
            "comprobante": ComprobanteFiscal.objects.get(tipo="B04").pk,
        })
        self.assertRedirects(response, reverse("facturacion"))
        self.assertFalse(Factura.objects.filter(empresa=self.empresa).exists())

    def test_comprobante_consumido_no_se_modifica_ni_elimina(self):
        usado = ComprobanteFiscal.objects.create(
            empresa=self.empresa, tipo="B04", ncf="B0400000001", usado=True,
            fecha_uso=date.today(), fecha_validez=date.today() + timedelta(days=30),
        )
        self.client.force_login(self.owner)
        self.client.post(reverse("crear_comprobante_fiscal"), {
            "tipo": "B03", "ncf": usado.ncf, "fecha_validez": (date.today() + timedelta(days=60)).isoformat(),
        })
        self.client.post(reverse("editar_comprobante", args=[usado.pk]), {
            "tipo": "B03", "ncf": "B0300000099", "fecha_validez": date.today().isoformat(),
        })
        self.assertEqual(self.client.get(reverse("eliminar_comprobante", args=[usado.pk])).status_code, 405)
        self.client.post(reverse("eliminar_comprobante", args=[usado.pk]))
        usado.refresh_from_db()
        self.assertEqual((usado.tipo, usado.ncf, usado.usado), ("B04", "B0400000001", True))

    def test_registro_individual_y_rango_muestran_b03_b04(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("facturacion"))
        self.assertContains(response, "B03 - Nota de débito", count=2)
        self.assertContains(response, "B04 - Nota de crédito", count=2)
