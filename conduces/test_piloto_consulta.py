"""Pruebas de peticiones reales: la interfaz nunca es el control de autorización."""
from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Empresa, EmpresaSaaS, PerfilUsuario, ProductoFacturacion
from .piloto_consulta import PilotoConsultaMiddleware


@override_settings(SASTRE_PILOTO_CONSULTA="")
class PilotoConsultaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.usuario = User.objects.create_user("piloto-local")
        cls.otra = User.objects.create_user("otra-identidad")
        titular = User.objects.create_user("titular-local")
        cls.operativa = Empresa.objects.create(usuario=titular, nombre="Pan de ensayo", modulo_facturacion=True)
        cls.saas = EmpresaSaaS.objects.create(
            pk=7, empresa_operativa=cls.operativa, nombre="Empresa de ensayo",
            correo="solo-lectura@example.test", requiere_pago=False,
        )
        cls.perfil = PerfilUsuario.objects.create(
            user=cls.usuario, empresa=cls.saas, rol="admin_empresa", activo=True,
        )
        cls.lecturas = Permission.objects.filter(
            content_type__app_label="comercial",
            codename__in=[
                "view_facturaventa", "view_cuentaporcobrar",
                "view_notacreditoventa", "view_notadebitoventa",
            ],
        )
        cls.usuario.user_permissions.set(cls.lecturas)
        grupo = Group.objects.create(name="Edición preexistente de ensayo")
        grupo.permissions.add(
            Permission.objects.get(content_type__app_label="conduces", codename="add_productofacturacion"),
            Permission.objects.get(content_type__app_label="comercial", codename="registrar_cobro"),
        )
        cls.usuario.groups.add(grupo)

    def setUp(self):
        self.config = f"{self.usuario.pk}:{self.saas.pk}:{self.operativa.pk}"
        self.client.force_login(self.usuario)
        self.lista = reverse("comercial:cxc_lista")
        self.alta = reverse("crear_producto_facturacion")
        self.datos = {"categoria": "PAN", "nombre": "Producto sintético", "precio_sin_itbis": "30"}

    def test_activacion_explicita_no_depende_del_cliente(self):
        with self.settings(SASTRE_PILOTO_CONSULTA=self.config):
            self.assertRedirects(self.client.get(reverse("inicio")), reverse("facturacion"))
            for url in (reverse("facturacion"), self.lista + "?q=F&saldo=cero", reverse("comercial:notas_historial")):
                with self.subTest(url=url):
                    respuesta = self.client.get(url)
                    self.assertContains(respuesta, "Solo consulta")
                    self.assertNotContains(respuesta, 'method="post"', html=False)
                    self.assertIn("no-store", respuesta["Cache-Control"])
            self.assertEqual(self.client.head(self.lista).status_code, 200)
            self.assertEqual(self.client.post(self.alta, self.datos).status_code, 403)
            self.assertFalse(ProductoFacturacion.objects.filter(empresa=self.operativa).exists())
            self.assertTrue(self.usuario.has_perm("conduces.add_productofacturacion"))
        # Un nuevo proceso sin el perímetro recupera la política habitual.
        ordinario = Client()
        ordinario.force_login(self.usuario)
        self.assertEqual(ordinario.post(self.alta, self.datos).status_code, 302)
        self.assertTrue(ProductoFacturacion.objects.filter(empresa=self.operativa).exists())

    def test_ni_permisos_acumulados_ni_url_directa_habilitan_escritura(self):
        with self.settings(SASTRE_PILOTO_CONSULTA=self.config):
            for metodo in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
                for url in (self.lista, self.alta, reverse("comercial:factura_cobrar", args=[1])):
                    with self.subTest(metodo=metodo, url=url):
                        self.assertEqual(self.client.generic(metodo, url).status_code, 403)
            for url in ("?empresa_id=8", "?piloto=0", "?next=/admin/", "?_method=POST"):
                self.assertEqual(self.client.get(self.lista + url).status_code, 403)
            self.assertEqual(self.client.get(self.lista, HTTP_X_HTTP_METHOD_OVERRIDE="POST").status_code, 403)
            self.assertEqual(self.client.get(reverse("mi_empresa")).status_code, 403)
            self.assertEqual(self.client.get(reverse("comercial:nota_crear", args=[1])).status_code, 403)
            self.assertEqual(self.client.get("/admin/").status_code, 403)
            self.assertEqual(self.client.get(reverse("logout_usuario")).status_code, 302)

    def test_comprueba_vigencia_empresa_y_sesion_en_cada_peticion(self):
        with self.settings(SASTRE_PILOTO_CONSULTA=self.config):
            self.assertEqual(self.client.get(self.lista).status_code, 200)
            for modelo, campo in ((self.saas, "activa"), (self.operativa, "activa"),
                                  (self.operativa, "modulo_facturacion"), (self.perfil, "activo")):
                with self.subTest(campo=campo):
                    setattr(modelo, campo, False)
                    modelo.save(update_fields=[campo])
                    self.assertEqual(self.client.get(self.lista).status_code, 403)
                    setattr(modelo, campo, True)
                    modelo.save(update_fields=[campo])
            sesion = self.client.session
            sesion["empresa_id"] = 8
            sesion.save()
            self.assertEqual(self.client.get(self.lista).status_code, 403)

    def test_admin_sin_una_lectura_no_sustituye_el_permiso(self):
        with self.settings(SASTRE_PILOTO_CONSULTA=self.config):
            for permiso in self.lecturas:
                self.usuario.user_permissions.remove(permiso)
                self.assertEqual(self.client.get(reverse("facturacion")).status_code, 403)
                self.usuario.user_permissions.add(permiso)
            self.perfil.rol = "consulta"
            self.perfil.save(update_fields=["rol"])
            self.assertEqual(self.client.get(self.lista).status_code, 403)

    def test_destino_incorrecto_no_libera_la_identidad(self):
        for configuracion in (f"{self.usuario.pk}:8:{self.operativa.pk}", f"{self.config}8"):
            with self.settings(SASTRE_PILOTO_CONSULTA=configuracion):
                self.assertEqual(self.client.get(self.lista).status_code, 403)
                self.assertEqual(self.client.post(self.alta, self.datos).status_code, 403)

    def test_identidad_fuera_del_alcance_no_cambia(self):
        with self.settings(SASTRE_PILOTO_CONSULTA=f"{self.otra.pk}:7:{self.operativa.pk}"):
            self.assertEqual(self.client.get(self.lista).status_code, 200)
            self.assertNotContains(self.client.get(reverse("facturacion")), "Solo consulta")
            self.assertEqual(self.client.get(reverse("mi_empresa")).status_code, 200)

    def test_configuracion_invalida_no_se_ignora(self):
        with self.settings(SASTRE_PILOTO_CONSULTA="1:7"):
            with self.assertRaises(ImproperlyConfigured):
                PilotoConsultaMiddleware(lambda request: None)
