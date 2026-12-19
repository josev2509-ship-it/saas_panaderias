from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from auditoria.models import EventoAuditoria
from .models import AsignacionRolEmpresa, Empresa, EmpresaSaaS, PerfilUsuario
from .roles_empresa import ROLES_EMPRESA, asignar_roles


User = get_user_model()


class CompanyUsersRolesTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("admin@jar.test", password="Test123!")
        self.operador = User.objects.create_user("operador@jar.test", password="Test123!")
        self.otro = User.objects.create_user("otro@tenant.test", password="Test123!")
        self.empresa = Empresa.objects.create(usuario=self.admin, nombre="JAR PROVISIONES ABINAI, SRL", modulo_facturacion=True, modulo_inventario=True, modulo_nomina=True, modulo_rutas=True)
        self.saas = EmpresaSaaS.objects.create(nombre=self.empresa.nombre, correo="jar@test", activa=True, requiere_pago=False, empresa_operativa=self.empresa)
        self.admin_perfil = PerfilUsuario.objects.create(user=self.admin, empresa=self.saas, rol="admin_empresa", activo=True)
        self.operador_perfil = PerfilUsuario.objects.create(user=self.operador, empresa=self.saas, rol="consulta", activo=True)
        self.otra_empresa = Empresa.objects.create(usuario=self.otro, nombre="Otro tenant")
        self.otro_saas = EmpresaSaaS.objects.create(nombre="Otro tenant", correo="otro@test", activa=True, requiere_pago=False, empresa_operativa=self.otra_empresa)
        self.otro_perfil = PerfilUsuario.objects.create(user=self.otro, empresa=self.otro_saas, rol="admin_empresa", activo=True)

    def test_admin_lista_solo_usuarios_de_su_empresa(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("usuarios_roles_empresa"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.operador.username)
        self.assertNotContains(response, self.otro.username)

    def test_usuario_operativo_no_administra_roles(self):
        self.client.force_login(self.operador)
        self.assertEqual(self.client.get(reverse("usuarios_roles_empresa")).status_code, 403)
        self.assertEqual(self.client.post(reverse("editar_usuario_roles_empresa", args=[self.admin_perfil.pk]), {"roles": ["vista_general"]}).status_code, 403)

    def test_post_manipulado_no_asigna_otro_tenant_ni_rol_desconocido(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("editar_usuario_roles_empresa", args=[self.otro_perfil.pk])).status_code, 404)
        with self.assertRaises(PermissionDenied):
            asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"soporte_sastre"})

    def test_multiples_roles_acumulan_permisos_y_auditan(self):
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"vista_general", "finanzas_facturacion"})
        self.operador = User.objects.get(pk=self.operador.pk)
        self.assertTrue(self.operador.has_perm("comercial.view_notacreditoventa"))
        self.assertTrue(self.operador.has_perm("comercial.add_notadebitoventa"))
        self.assertFalse(self.operador.has_perm("comercial.autorizar_anulacion_nota"))
        self.assertFalse(self.operador.has_perm("comercial.ejecutar_anulacion_nota"))
        self.assertFalse(self.operador.has_perm("contabilidad.contabilizar_asiento"))
        self.assertFalse(self.operador.is_superuser)
        self.assertTrue(EventoAuditoria.objects.filter(accion="EDITAR", object_id=self.operador_perfil.pk).exists())

    def test_vista_general_es_solo_lectura(self):
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"vista_general"})
        self.operador = User.objects.get(pk=self.operador.pk)
        self.assertTrue(self.operador.has_perm("comercial.view_cliente"))
        self.assertFalse(self.operador.has_perm("comercial.change_cliente"))
        self.assertFalse(self.operador.has_perm("conduces.change_empresa"))

    def test_modulo_no_habilitado_impide_asignar_rol(self):
        self.empresa.modulo_nomina = False
        self.empresa.save(update_fields=("modulo_nomina",))
        with self.assertRaises(PermissionDenied):
            asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"rrhh_nomina"})

    def test_no_se_desactiva_ultimo_admin(self):
        self.client.force_login(self.admin)
        self.assertRedirects(
            self.client.post(reverse("cambiar_estado_usuario_empresa", args=[self.admin_perfil.pk])),
            reverse("usuarios_roles_empresa"),
        )
        self.admin_perfil.refresh_from_db()
        self.assertTrue(self.admin_perfil.activo)

    def test_grupos_gestionados_no_incluyen_permisos_criticos(self):
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={r.codigo for r in ROLES_EMPRESA})
        permisos = set(Group.objects.filter(name__in=[r.nombre for r in ROLES_EMPRESA]).values_list("permissions__codename", flat=True))
        self.assertNotIn("autorizar_anulacion_nota", permisos)
        self.assertNotIn("ejecutar_anulacion_nota", permisos)
        self.assertNotIn("contabilizar_asiento", permisos)
        self.assertNotIn("anular_factura_venta", permisos)
        self.assertNotIn("revertir_cobro", permisos)
        self.assertNotIn("cerrar_periodo_contable", permisos)
        self.assertNotIn("view_transaction_engine", permisos)

    def test_revocar_rol_retira_grupo_y_permisos_gestionados(self):
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"finanzas_facturacion"})
        self.operador = User.objects.get(pk=self.operador.pk)
        self.assertTrue(self.operador.has_perm("comercial.view_notacreditoventa"))
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos=set())
        self.operador = User.objects.get(pk=self.operador.pk)
        self.assertFalse(self.operador.has_perm("comercial.view_notacreditoventa"))
        self.assertFalse(self.operador.groups.filter(name="Contabilidad, Finanzas y Facturación").exists())
        self.assertFalse(self.operador_perfil.asignaciones_roles.exists())

    def test_admin_asignado_por_rol_puede_gestionar_su_tenant(self):
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"administracion_empresa"})
        asignar_roles(actor=self.operador, perfil=self.admin_perfil, codigos={"administracion_empresa"})
        self.assertTrue(self.admin_perfil.asignaciones_roles.filter(codigo_rol="administracion_empresa").exists())

    def test_empresa_inactiva_no_permite_administrar_ni_asignar(self):
        self.saas.activa = False
        self.saas.save(update_fields=("activa",))
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("usuarios_roles_empresa")).status_code, 403)
        with self.assertRaises(PermissionDenied):
            asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"vista_general"})

    def test_crear_usuario_rechaza_get(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("crear_usuario_empresa")).status_code, 405)

    def test_finanzas_habilita_nc_nd_y_revocacion_bloquea_url_directa(self):
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"finanzas_facturacion"})
        self.client.force_login(self.operador)
        credito = reverse("comercial:notas_lista", args=["credito"])
        debito = reverse("comercial:notas_lista", args=["debito"])
        self.assertEqual(self.client.get(credito).status_code, 200)
        self.assertEqual(self.client.get(debito).status_code, 200)
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos=set())
        self.operador = User.objects.get(pk=self.operador.pk)
        self.client.force_login(self.operador)
        self.assertEqual(self.client.get(credito).status_code, 403)
        self.assertEqual(self.client.get(debito).status_code, 403)

    def test_creacion_asigna_tenant_y_multiples_roles_desde_post(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("crear_usuario_empresa"), {
            "nombre": "Finanzas", "correo": "finanzas@jar.test", "password": "Test123!",
            "empresa_id": self.otro_saas.pk,
            "roles": ["vista_general", "finanzas_facturacion"],
        })
        self.assertRedirects(response, reverse("usuarios_roles_empresa"))
        perfil = PerfilUsuario.objects.get(user__username="finanzas@jar.test")
        self.assertEqual(perfil.empresa, self.saas)
        self.assertSetEqual(set(perfil.asignaciones_roles.values_list("codigo_rol", flat=True)), {"vista_general", "finanzas_facturacion"})

    def test_admin_puede_desactivar_y_reactivar_usuario_del_mismo_tenant(self):
        self.client.force_login(self.admin)
        url = reverse("cambiar_estado_usuario_empresa", args=[self.operador_perfil.pk])
        self.assertRedirects(self.client.post(url), reverse("usuarios_roles_empresa"))
        self.operador_perfil.refresh_from_db()
        self.operador.refresh_from_db()
        self.assertFalse(self.operador_perfil.activo)
        self.assertFalse(self.operador.is_active)
        self.assertRedirects(self.client.post(url), reverse("usuarios_roles_empresa"))
        self.operador_perfil.refresh_from_db()
        self.assertTrue(self.operador_perfil.activo)

    def test_navegacion_financiera_muestra_nc_nd_y_oculta_areas_no_asignadas(self):
        asignar_roles(actor=self.admin, perfil=self.operador_perfil, codigos={"finanzas_facturacion"})
        self.client.force_login(self.operador)
        response = self.client.get(reverse("inicio"))
        self.assertContains(response, "Notas de crédito")
        self.assertContains(response, "Notas de débito")
        self.assertNotContains(response, 'data-group="inventario"')
        self.assertNotContains(response, 'data-group="rrhh"')
        self.assertNotContains(response, 'data-group="administracion"')
