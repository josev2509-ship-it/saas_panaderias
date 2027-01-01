"""La ruta de archivos no puede convertirse en un segundo canal de autorización."""
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from conduces.models import Empresa
from documentos.models import Documento
from .test_cartera_08a import escenario, huella


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class SoportePrivado(TestCase):
    def setUp(self):
        escenario(self)
        self.lecturas = Permission.objects.filter(codename__in=("view_documento", "view_cuentaporpagarenterprise"))
        self.assertEqual(self.lecturas.count(), 2)
        self.propietario = User.objects.create_user("titular-sintetico")
        self.propietario.user_permissions.set(self.lecturas)
        self.user.user_permissions.set(self.lecturas)
        self.client.force_login(self.user)

    def soporte(self, privado, objeto=None):
        objeto = objeto or self.account
        return Documento.objects.create(
            empresa=self.empresa, content_type=ContentType.objects.get_for_model(objeto),
            object_id=objeto.pk, titulo="Muestra P2P", creado_por=self.propietario,
            confidencial=privado, nombre_original="demo.txt", extension="txt", tamano_bytes=4,
            archivo=SimpleUploadedFile("demo.txt", b"demo")
        )

    def comprobar(self, doc, estado):
        antes = huella()
        for url in [reverse("documentos:descargar", args=[doc.pk]), doc.archivo.url]:
            for params in [{}, {"download": "1", "empresa_id": self.empresa.pk}]:
                respuesta = self.client.get(url, params)
                contenido = b"".join(respuesta.streaming_content) if respuesta.streaming else respuesta.content
                self.assertEqual(respuesta.status_code, estado, url)
                if estado == 200:
                    self.assertEqual(contenido, b"demo")
                else:
                    self.assertNotIn(b"demo", contenido)
        self.assertEqual(huella(), antes)

    def test_f05_confidencial_ajeno_misma_empresa(self):
        self.comprobar(self.soporte(True), 404)

    def test_f05_permiso_revocado(self):
        doc = self.soporte(False)
        self.comprobar(doc, 200)
        for permiso in self.lecturas:
            self.user.user_permissions.set(self.lecturas.exclude(pk=permiso.pk))
            self.client.force_login(self.user)
            self.comprobar(doc, 404)

    def test_f05_proveedor_con_permisos_de_cxp_no_sustituye_permiso_de_origen(self):
        doc = self.soporte(False, self.proveedor)
        self.comprobar(doc, 404)
        permiso = Permission.objects.get(content_type__app_label="compras", codename="view_proveedor")
        self.user.user_permissions.add(permiso)
        self.client.force_login(self.user)
        self.comprobar(doc, 200)

    def test_f05_archivo_protegido_no_se_abre_sin_acceso(self):
        doc = self.soporte(True)
        with patch.object(doc.archivo.storage, "open", side_effect=AssertionError("Se intentó abrir el soporte")):
            self.comprobar(doc, 404)
            self.assertEqual(self.client.head(doc.archivo.url).status_code, 404)

    def test_otro_tenant(self):
        externo = User.objects.create_user("operador-externo")
        Empresa.objects.create(usuario=externo, nombre="Empresa ajena", modulo_compras=True)
        externo.user_permissions.set(self.lecturas)
        self.client.force_login(externo)
        self.comprobar(self.soporte(False), 404)

    def test_f05_creador_sin_excepcion_si_pierde_permiso(self):
        doc = self.soporte(True)
        doc.creado_por = self.user
        doc.save(update_fields=["creado_por"])
        self.comprobar(doc, 200)
        self.user.user_permissions.clear()
        self.client.force_login(self.user)
        self.comprobar(doc, 404)

    def test_f05_sin_sesion_y_piloto_no_pueden_servir_archivo(self):
        doc = self.soporte(False)
        self.client.logout()
        for ruta in (doc.archivo.url, reverse("documentos:descargar", args=(doc.pk,))):
            self.assertEqual(self.client.get(ruta).status_code, 302)
        with self.settings(SASTRE_PILOTO_CONSULTA=f"{self.user.pk}:7:7"):
            # La terna se lee al inicializar el middleware, antes de resolver la ruta.
            self.client = self.client_class()
            self.client.force_login(self.user)
            self.comprobar(doc, 403)
