from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.sessions.middleware import SessionMiddleware
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .models import Empresa, EmpresaSaaS, PerfilUsuario


User = get_user_model()


class CompanyConfigurationAccessTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.normal = User.objects.create_user(username="cliente_config", password="Test123!")
        self.support = User.objects.create_user(
            username="soporte_config", password="Test123!", is_staff=True
        )
        self.superuser = User.objects.create_superuser(
            username="super_config", email="super@example.com", password="Test123!"
        )
        group = Group.objects.create(name="Soporte SASTRE")
        self.support.groups.add(group)
        self.saas = EmpresaSaaS.objects.create(
            nombre="Cliente Config",
            correo="cliente@example.com",
            activa=True,
            requiere_pago=False,
        )
        PerfilUsuario.objects.create(
            user=self.normal,
            empresa=self.saas,
            rol="admin_empresa",
            activo=True,
            correo_validado=True,
        )
        self.empresa = Empresa.objects.create(
            usuario=self.normal,
            nombre="Cliente Config",
            correo="cliente@example.com",
        )
        self.saas.empresa_operativa = self.empresa
        self.saas.save(update_fields=["empresa_operativa"])
        self.operativo = User.objects.create_user(
            username="operativo_config", email="operativo_config@example.com", password="Test123!"
        )
        self.consulta = User.objects.create_user(
            username="consulta_config", email="consulta_config@example.com", password="Test123!"
        )
        PerfilUsuario.objects.create(user=self.operativo, empresa=self.saas, rol="operaciones", activo=True)
        PerfilUsuario.objects.create(user=self.consulta, empresa=self.saas, rol="consulta", activo=True)

        self.otro_admin = User.objects.create_user(
            username="otro_admin", email="otro_admin@example.com", password="Test123!"
        )
        self.otra_empresa = Empresa.objects.create(usuario=self.otro_admin, nombre="Otra empresa")
        self.otro_saas = EmpresaSaaS.objects.create(
            nombre="Otra empresa",
            correo="otra@example.com",
            activa=True,
            requiere_pago=False,
            empresa_operativa=self.otra_empresa,
        )
        PerfilUsuario.objects.create(
            user=self.otro_admin,
            empresa=self.otro_saas,
            rol="admin_empresa",
            activo=True,
        )

    def render_shell(self, user):
        request = self.factory.get("/")
        SessionMiddleware(lambda current_request: None).process_request(request)
        request.session.save()
        request.user = user
        return render_to_string(
            "base.html", {"empresa": self.empresa}, request=request
        )

    def test_superusuario_ve_configuracion_global_de_empresas(self):
        html = self.render_shell(self.superuser)
        self.assertIn("Configuración de empresas", html)
        self.assertIn(reverse("soporte_empresas"), html)

    def test_soporte_sastre_ve_configuracion_global_de_empresas(self):
        html = self.render_shell(self.support)
        self.assertIn("Configuración de empresas", html)
        self.assertIn(reverse("soporte_empresas"), html)

    def test_cliente_normal_no_ve_configuracion_global_de_empresas(self):
        self.assertNotIn("Configuración de empresas", self.render_shell(self.normal))

    def test_cliente_normal_no_puede_abrir_administracion_global(self):
        self.client.force_login(self.normal)
        response = self.client.get(reverse("soporte_empresas"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("soporte_login")))

    def test_superusuario_puede_abrir_administracion_global(self):
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(reverse("soporte_empresas")).status_code, 200)

    def test_soporte_sastre_puede_abrir_administracion_global(self):
        self.client.force_login(self.support)
        self.assertEqual(self.client.get(reverse("soporte_empresas")).status_code, 200)

    def test_cliente_accede_solo_a_configuracion_de_su_empresa(self):
        self.client.force_login(self.normal)
        response = self.client.get(reverse("mi_empresa"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["empresa"], self.empresa)
        self.assertNotContains(response, "Configuración de empresas")

    def test_admin_empresa_ve_administracion_sin_permiso_tecnico(self):
        html = self.render_shell(self.normal)
        self.assertIn("<summary>Administración</summary>", html)
        self.assertIn("<span>Empresa</span>", html)
        self.assertIn("Usuarios y Roles", html)
        self.assertIn("Suscripción y módulos", html)
        self.assertNotIn("Motor transaccional y auditoría", html)
        self.assertNotIn("<span>Numeraciones</span>", html)

    def test_usuarios_no_administradores_no_ven_administracion_empresarial(self):
        self.assertNotIn("<summary>Administración</summary>", self.render_shell(self.operativo))
        self.assertNotIn("<summary>Administración</summary>", self.render_shell(self.consulta))

    def test_operativo_y_consulta_no_modifican_empresa(self):
        for user in (self.operativo, self.consulta):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.post(reverse("mi_empresa"), {"nombre": "Manipulada"})
                self.assertEqual(response.status_code, 403)
                self.empresa.refresh_from_db()
                self.assertEqual(self.empresa.nombre, "Cliente Config")

    def test_admin_no_puede_activar_modulos_mediante_post(self):
        self.empresa.modulo_inventario = False
        self.empresa.modulo_nomina = False
        self.empresa.save(update_fields=["modulo_inventario", "modulo_nomina"])
        self.client.force_login(self.normal)
        response = self.client.post(reverse("mi_empresa"), {
            "nombre": self.empresa.nombre,
            "correo": self.empresa.correo,
            "numero_inicial_conduce": "0001",
            "modulo_inventario": "on",
            "modulo_nomina": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.empresa.refresh_from_db()
        self.assertFalse(self.empresa.modulo_inventario)
        self.assertFalse(self.empresa.modulo_nomina)

    def test_listado_de_usuarios_se_limita_al_tenant_efectivo(self):
        self.client.force_login(self.normal)
        response = self.client.get(reverse("usuarios_roles_empresa"))
        self.assertContains(response, self.operativo.email)
        self.assertContains(response, self.consulta.email)
        self.assertNotContains(response, self.otro_admin.email)

    def test_empresa_id_manipulada_no_permite_modificar_otro_tenant(self):
        self.client.force_login(self.otro_admin)
        response = self.client.post(reverse("mi_empresa"), {
            "empresa_id": self.empresa.pk,
            "nombre": "Otra empresa actualizada",
            "correo": "otra@example.com",
            "numero_inicial_conduce": "0001",
        })
        self.assertEqual(response.status_code, 302)
        self.empresa.refresh_from_db()
        self.otra_empresa.refresh_from_db()
        self.assertEqual(self.empresa.nombre, "Cliente Config")
        self.assertEqual(self.otra_empresa.nombre, "Otra empresa actualizada")

    def test_usuario_nuevo_se_asigna_siempre_al_tenant_efectivo(self):
        self.client.force_login(self.normal)
        response = self.client.post(reverse("crear_usuario_empresa"), {
            "empresa_id": self.otro_saas.pk,
            "nombre": "Usuario",
            "apellido": "Propio",
            "correo": "usuario.propio@example.com",
            "password": "Segura123!",
            "rol": "consulta",
        })
        self.assertEqual(response.status_code, 302)
        perfil = PerfilUsuario.objects.get(user__username="usuario.propio@example.com")
        self.assertEqual(perfil.empresa, self.saas)
        self.assertNotEqual(perfil.empresa, self.otro_saas)

    def test_usuario_tecnico_conserva_solo_sus_accesos_tecnicos(self):
        tecnico = User.objects.create_user(username="tecnico_config", password="Test123!")
        PerfilUsuario.objects.create(user=tecnico, empresa=self.saas, rol="operaciones", activo=True)
        tecnico.user_permissions.add(
            Permission.objects.get(content_type__app_label="core", codename="view_transaction_engine")
        )
        html = self.render_shell(tecnico)
        self.assertIn("<summary>Administración</summary>", html)
        self.assertIn("Motor transaccional y auditoría", html)
        self.assertNotIn("Usuarios y Roles", html)
        self.assertNotIn("Suscripción y módulos", html)

    def test_admin_sin_permisos_tecnicos_no_accede_motor_ni_numeraciones(self):
        self.client.force_login(self.normal)
        self.assertEqual(self.client.get(reverse("core:motor_dashboard")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:secuencias")).status_code, 403)

    def test_hub_administrativo_filtra_tarjetas_por_autorizacion(self):
        self.client.force_login(self.normal)
        response = self.client.get(reverse("core:enterprise_module", args=["administracion"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Empresa")
        self.assertContains(response, "Usuarios")
        self.assertContains(response, "Suscripción y módulos")
        self.assertNotContains(response, "Motor transaccional y auditoría")
        self.assertNotContains(response, "Numeraciones")
