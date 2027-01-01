"""Productos de Facturación: permisos por operación, con empresas sintéticas."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from .models import ComprobanteFiscal, Empresa, EmpresaSaaS, Factura, PerfilUsuario, ProductoFacturacion


class PermisosProductoFacturacionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operador = get_user_model().objects.create_user(username="operador-demo")
        cls.empresa = Empresa.objects.create(
            usuario=cls.operador, nombre="Empresa de prueba", modulo_facturacion=True,
        )
        otra = Empresa.objects.create(
            usuario=get_user_model().objects.create_user(username="otra-demo"),
            nombre="Otra de prueba", modulo_facturacion=True,
        )
        cls.propio = ProductoFacturacion.objects.create(
            empresa=cls.empresa, categoria="PAN", nombre_factura="Propio", precio_sin_itbis=20,
        )
        cls.ajeno = ProductoFacturacion.objects.create(
            empresa=otra, categoria="PAN", nombre_factura="Ajeno", precio_sin_itbis=35,
        )

    def setUp(self):
        self.client.force_login(self.operador)
        self.crear = reverse("crear_producto_facturacion")
        self.editar = reverse("editar_producto_facturacion", args=[self.propio.pk])
        self.eliminar = reverse("eliminar_producto_facturacion", args=[self.propio.pk])
        self.form = {"nombre": "Prueba", "nombre_factura": "Prueba", "categoria": "GALLETA",
                     "precio_sin_itbis": "17,20", "porcentaje_itbis": "18", "activo": "on"}

    def permisos(self, *acciones):
        self.operador.user_permissions.set([
            Permission.objects.get(content_type__app_label="conduces",
                                   codename=f"{accion}_productofacturacion")
            for accion in acciones
        ])

    def estado(self):
        return [list(m.objects.order_by("pk").values()) for m in
                (ProductoFacturacion, ComprobanteFiscal, Factura)]

    def test_modulo_no_concede_escritura(self):
        anterior = self.estado()
        with patch.object(ProductoFacturacion.objects, "update_or_create") as alta, \
                patch.object(ProductoFacturacion, "save") as guardar, \
                patch.object(ProductoFacturacion, "delete") as borrar:
            for url in [self.crear, self.editar, self.eliminar]:
                with self.subTest(url=url):
                    self.assertEqual(self.client.post(url, self.form).status_code, 403)
            alta.assert_not_called()
            guardar.assert_not_called()
            borrar.assert_not_called()
        self.assertEqual(self.estado(), anterior)

    def test_consultar_sin_escrituras(self):
        self.permisos("view")
        anterior = self.estado()
        respuesta = self.client.get(reverse("facturacion"), {"empresa": self.ajeno.empresa_id})
        self.assertContains(respuesta, "Propio")
        self.assertNotContains(respuesta, "Ajeno")
        for url in [self.crear, self.editar, self.eliminar]:
            self.assertNotContains(respuesta, url)
            self.assertIn(self.client.get(url).status_code, (403, 405))
            self.assertEqual(self.client.post(url, self.form).status_code, 403)
        self.assertEqual(self.estado(), anterior)

    def test_alta_no_puede_actualizar_por_categoria(self):
        self.permisos("add")
        anterior = self.estado()
        with patch.object(ProductoFacturacion, "save") as guardar:
            self.assertEqual(self.client.post(self.crear, dict(self.form, categoria="PAN")).status_code, 403)
            guardar.assert_not_called()
        self.assertEqual(self.estado(), anterior)
        self.assertRedirects(self.client.post(self.crear, dict(self.form, empresa=self.ajeno.empresa_id)),
                             reverse("facturacion"), fetch_redirect_response=False)
        self.assertEqual(ProductoFacturacion.objects.get(categoria="GALLETA").empresa_id, self.empresa.pk)

    def test_cambio_no_puede_crear_ni_eliminar(self):
        self.permisos("change")
        anterior = self.estado()
        self.assertEqual(self.client.post(self.crear, self.form).status_code, 403)
        self.assertEqual(self.client.post(self.eliminar).status_code, 403)
        self.assertEqual(self.estado(), anterior)
        self.assertEqual(self.client.get(self.editar).status_code, 200)
        self.assertEqual(self.client.post(self.editar, dict(self.form, categoria="PAN")).status_code, 302)
        self.propio.refresh_from_db()
        self.assertEqual(self.propio.nombre_factura, "Prueba")

    def test_guardado_actualiza_solo_categoria_propia(self):
        self.permisos("add", "change")
        res = self.client.post(self.crear, dict(self.form, categoria="PAN", empresa=self.ajeno.empresa_id))
        self.assertRedirects(res, reverse("facturacion"), fetch_redirect_response=False)
        self.assertEqual(ProductoFacturacion.objects.count(), 2)
        self.propio.refresh_from_db()
        self.ajeno.refresh_from_db()
        self.assertEqual((self.propio.nombre_factura, self.ajeno.nombre_factura), ("Prueba", "Ajeno"))

    def test_otra_empresa_incluso_con_permisos(self):
        self.permisos("add", "change", "delete")
        anterior = self.estado()
        for accion in ["editar", "eliminar"]:
            url = reverse(f"{accion}_producto_facturacion", args=[self.ajeno.pk])
            self.assertEqual(self.client.post(url, dict(self.form, empresa=self.ajeno.empresa_id)).status_code, 404)
        self.assertEqual(self.estado(), anterior)

    def test_baja_propia_solo_post(self):
        self.permisos("delete")
        anterior = self.estado()
        self.assertEqual(self.client.get(self.eliminar).status_code, 405)
        self.assertEqual(self.estado(), anterior)
        self.assertEqual(self.client.post(self.eliminar).status_code, 302)
        self.assertEqual(list(ProductoFacturacion.objects.values_list("pk", flat=True)), [self.ajeno.pk])

    def test_permiso_no_reactiva_modulo(self):
        self.permisos("add", "change", "delete")
        self.empresa.modulo_facturacion = False
        self.empresa.save(update_fields=["modulo_facturacion"])
        anterior = self.estado()
        for url in [self.crear, self.editar, self.eliminar]:
            self.assertEqual(self.client.post(url, self.form).status_code, 403)
        self.assertEqual(self.estado(), anterior)

    def test_anonimo_no_accede(self):
        self.client.logout()
        anterior = self.estado()
        for url in [self.crear, self.editar, self.eliminar]:
            self.assertEqual(self.client.post(url, self.form).status_code, 302)
        self.assertEqual(self.estado(), anterior)

    def test_conflicto_de_alta_no_degrada_a_cambio(self):
        self.permisos("add")
        anterior = self.estado()
        # La categoría aparece entre la lectura y el INSERT. Simula el
        # conflicto de unicidad sin decir que hay dos conexiones reales.
        with patch.object(ProductoFacturacion.objects, "filter") as consulta:
            consulta.return_value.select_for_update.return_value.first.side_effect = [None, self.propio]
            with patch.object(ProductoFacturacion.objects, "create", side_effect=IntegrityError) as alta:
                self.assertEqual(self.client.post(self.crear, dict(self.form, categoria="PAN")).status_code, 403)
                alta.assert_called_once()
        self.assertEqual(self.estado(), anterior)

    def test_administrador_de_empresa_sin_permiso_de_modelo(self):
        saas = EmpresaSaaS.objects.create(
            nombre="Piloto sintético", empresa_operativa=self.empresa,
            correo="ensayo@example.test", rnc="", requiere_pago=False,
        )
        PerfilUsuario.objects.create(user=self.operador, rol="admin_empresa", empresa=saas, activo=True)
        anterior = self.estado()
        self.assertEqual(self.client.get(reverse("facturacion")).status_code, 200)
        for url in [self.crear, self.editar, self.eliminar]:
            self.assertEqual(self.client.post(url, self.form).status_code, 403)
        self.assertEqual(self.estado(), anterior)
