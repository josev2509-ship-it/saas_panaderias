import hashlib
import json
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader

from conduces.models import Empresa
from documentos.models import Documento, TipoDocumento
from nomina.models import PlantillaDocumentoRRHH
from .catalogo_gh import CONTRATOS, VARIABLE, resolver
from .formularios_gh import PrepararGH
from .models import (CentroTrabajo, ConfiguracionDocumentalGH, ContratoEmpleado, Departamento,
                     Empleado, EntidadFinancieraRRHH, Puesto, SolicitudDocumentoRRHH)


def pdf_texto(pdf):
    return "\n".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages)


def empresa_de_prueba(usuario, nombre="Trigo y Sol · Ensayo"):
    emp = Empresa.objects.create(usuario=usuario, nombre=nombre, modulo_nomina=True, rnc="101001001",
                                 direccion="Avenida del Trigal 52", ciudad="La Vega",
                                 correo="personas@example.test", telefono="809 555 0104",
                                 firmante_predeterminado="Mara Reyes", cargo_firmante_predeterminado="Gerente")
    buf = BytesIO()
    Image.new("RGB", (240, 94), "#184D86").save(buf, "PNG")
    emp.logo.save("marca.png", ContentFile(buf.getvalue()))
    return emp


def empleado_prueba(empresa, codigo="TEST-24", nombre="Inés", apellido="Soto"):
    return Empleado.objects.create(
        empresa=empresa, codigo=codigo, nombres=nombre, apellidos=apellido, identificacion="ID-" + codigo,
        puesto=Puesto.objects.get_or_create(empresa=empresa, codigo="01", defaults={"nombre": "Analista"})[0],
        departamento=Departamento.objects.get_or_create(
            empresa=empresa, codigo="02", defaults={"nombre": "Calidad"})[0],
        centro=CentroTrabajo.objects.get_or_create(
            empresa=empresa, codigo="03", defaults={"nombre": "Centro", "direccion": "Calle Uno 4"})[0],
        fecha_ingreso=timezone.localdate()-timedelta(days=45), salario=84000, sexo="Femenino",
        fecha_nacimiento=timezone.localdate().replace(year=1992, day=4, month=6), nacionalidad="Dominicana",
        estado_civil="Soltera", direccion="Residencial Este", frecuencia_pago="QUINCENAL",
    )


def caso(empresa, empleado, temporal=False, version=1):
    ref = timezone.localdate()
    return ContratoEmpleado.objects.create(
        empresa=empresa, empleado=empleado, version=version, tipo="TEMPORAL" if temporal else "INDEFINIDO",
        inicio=ref, fin=ref+timedelta(days=62) if temporal else None, salario=41250.25, puesto=empleado.puesto,
        jornada="Lunes a viernes, de 8:00 a 16:00", objeto="Mantener el inventario de insumos críticos.",
        lugar_prestacion=empleado.centro.nombre, anexos="I. Funciones y condiciones del puesto",
        motivo_temporal="Sustitución de la titular de inventario durante su licencia documentada." if temporal else "",
    )


def entrada(empleado, tipo, contrato=None):
    data = dict(empleado=empleado.pk, tipo=tipo, confirmar="on", tipo_documento_identidad="Pasaporte")
    if contrato:
        form = PrepararGH(empresa=empleado.empresa, consulta=data)
        for key in form.campos_caso:
            data[key] = "Documento acreditado de ensayo 28-A"
        data.update(
            contrato=contrato.pk, parte_huellas="FIRMAS", representante_edad="38",
            fecha_firma=timezone.localdate().isoformat(), causa_temporal_categoria="SUSTITUCION",
            revisar="on" if tipo == "TEMPORAL" else "",
        )
    return data


class EntornoGH:
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = override_settings(MEDIA_ROOT=tmp.name, STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        })
        patch.enable()
        self.addCleanup(patch.disable)
        self.actor = get_user_model().objects.create_superuser("pruebas-gh", "gh@example.test", "synthetic")
        self.empresa = empresa_de_prueba(self.actor)
        self.emp = empleado_prueba(self.empresa)
        self.gh = empleado_prueba(self.empresa, "TEST-30", "Lucía", "Peña")
        self.conf = ConfiguracionDocumentalGH.objects.create(empresa=self.empresa, encargado=self.gh, cargo="Encargada GH")
        self.client.force_login(self.actor)
        self.centro = reverse("rrhh:documentos_centro")

    def preparar(self, datos):
        vista = self.client.post(self.centro, datos)
        self.assertEqual(vista.status_code, 302, getattr(vista, "context", None) and vista.context["form"].errors)
        req = SolicitudDocumentoRRHH.objects.get(pk=vista.url.split("=")[-1])
        self.assertContains(self.client.get(vista.url), req.numero)
        return req

    def ruta(self, s):
        return reverse("nomina:documento_empleado", args=[s.empleado_id, s.tipo]) + f"?solicitud={s.pk}"

    def emitir(self, s):
        revision = s.snapshot["huella"]
        preview = self.client.get(self.ruta(s))
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(s.snapshot["documental"]["alertas"], [])
        res = self.client.post(self.ruta(s), {"revision": revision})
        self.assertEqual(res.status_code, 302, res.content[:300])
        s.refresh_from_db()
        pdf = self.client.get(self.ruta(s))
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(preview.content, pdf.content)
        self.assertEqual(hashlib.sha256(pdf.content).hexdigest(), s.snapshot["sha256"])
        return pdf_texto(pdf.content)


class DocumentosGestionTests(EntornoGH, TestCase):
    def test_laboral(self):
        s = self.preparar(entrada(self.emp, "LABORAL"))
        carta = self.emitir(s)
        self.assertIn("Lucía Peña", carta)
        self.assertNotIn("Mara Reyes", carta)
        self.assertNotIn("{{", carta)

    def test_contrato(self):
        c = caso(self.empresa, self.emp)
        s = self.preparar(entrada(self.emp, "CONTRATO", c))
        texto = self.emitir(s)
        self.assertIn("Mara Reyes", texto)
        self.assertIn("41,250.25", texto)
        self.assertNotIn("Lucía Peña", texto)
        self.assertGreaterEqual(len(PdfReader(BytesIO(self.client.get(self.ruta(s)).content)).pages), 2)

    def test_temporal(self):
        c = caso(self.empresa, self.emp, True)
        s = self.preparar(entrada(self.emp, "TEMPORAL", c))
        texto = self.emitir(s)
        self.assertIn("Sustitución de la titular", texto)
        self.assertNotIn("se pacta por tiempo indefinido", texto)

    def bloquea(self, solicitud):
        self.assertTrue(solicitud.snapshot["documental"]["alertas"])
        with CaptureQueriesContext(connection) as sql:
            self.assertEqual(self.client.post(self.ruta(solicitud), {
                "revision": solicitud.snapshot["huella"],
            }).status_code, 409)
        solicitud.refresh_from_db()
        self.assertIsNone(solicitud.documento_id)
        self.assertFalse(Documento.objects.exists())

    def test_pendientes_temporales_no_se_emiten_ni_cambian_de_modalidad(self):
        contrato = caso(self.empresa, self.emp, True)
        orig = entrada(self.emp, "TEMPORAL", contrato)
        for campo in ("parte_huellas", "causa_temporal_categoria", "revisar", "causa_temporal_soporte"):
            malos = orig.copy()
            malos.pop(campo)
            with self.subTest(campo=campo):
                self.bloquea(self.preparar(malos))
        for col, val in (("inicio", contrato.fin + timedelta(days=1)), ("motivo_temporal", "necesidad temporal"),
                         ("motivo_temporal", ""), ("fin", None), ("tipo", "OBRA")):
            with self.subTest(col=col):
                ContratoEmpleado.objects.filter(pk=contrato.pk).update(**{col: val})
                self.bloquea(self.preparar(orig))
                ContratoEmpleado.objects.filter(pk=contrato.pk).update(**{col: getattr(contrato, col)})
        self.bloquea(self.preparar(dict(orig, tipo="CONTRATO")))
        self.bloquea(self.preparar(dict(orig, causa_temporal_categoria="SUSTITUCION", datos_sustitucion="")))
        self.bloquea(self.preparar({"tipo": "TEMPORAL", "empleado": self.emp.pk}))
        self.assertEqual(self.client.post(reverse("nomina:documento_empleado",
                         args=(self.emp.pk, "TEMPORAL"))).status_code, 400)

    def test_seleccion_version_emision_unica_y_original(self):
        c = caso(self.empresa, self.emp)
        otro = caso(self.empresa, self.emp, version=2)
        otro.salario = 92345
        otro.save()
        falta = entrada(self.emp, "CONTRATO")
        self.bloquea(self.preparar(falta))
        d = entrada(self.emp, "CONTRATO", c)
        s = self.preparar(d)
        texto = self.emitir(s)
        self.assertNotIn("92,345.00", texto)
        self.assertEqual(s.contrato_id, c.pk)
        archivo = self.client.get(self.ruta(s)).content
        self.empresa.nombre = "Cambio de razón"
        self.empresa.save()
        self.emp.nombres = "Cambio"
        self.emp.save()
        c.salario = 50100
        c.firmado = True
        c.texto_firmado = "Testigo inalterado"
        c.save()
        PlantillaDocumentoRRHH.objects.create(empresa=self.empresa, tipo="CONTRATO", cuerpo="Complemento nuevo")
        self.assertEqual(self.client.post(self.ruta(s), {"revision": s.snapshot["huella"]}).status_code, 302)
        self.assertEqual((SolicitudDocumentoRRHH.objects.filter(documento__isnull=False).count(),
                          Documento.objects.count()), (1, 1))
        self.assertEqual(self.client.get(self.ruta(s) + "&download=1").content, archivo)
        self.assertEqual(self.client.get(self.centro + f"?solicitud={s.pk}&editar=1").status_code, 409)
        self.assertEqual(self.client.post(self.centro, d).status_code, 200)
        c.refresh_from_db()
        self.assertEqual(c.texto_firmado, "Testigo inalterado")
        self.assertEqual(self.client.get(self.ruta(s)).content, archivo)

    def test_lectura_cero_escrituras_rutas_y_archivo(self):
        s = self.preparar(entrada(self.emp, "LABORAL"))
        self.emitir(s)
        d = s.documento
        for path in [self.ruta(s), self.centro, self.centro + f"?solicitud={s.pk}",
                     reverse("documentos:descargar", args=[d.pk]), d.archivo.url]:
            for metodo in ("get", "head"):
                with self.subTest(path=path, metodo=metodo), CaptureQueriesContext(connection) as queries:
                    res = getattr(self.client, metodo)(path)
                    self.assertEqual(res.status_code, 200)
                    if res.streaming:
                        body = b"".join(res.streaming_content)
                        if metodo == "get":
                            self.assertTrue(body.startswith(b"%PDF"))
                    self.assertFalse([q for q in queries if re.match(
                        r"^\s*(?:INSERT|UPDATE|DELETE|CREATE|ALTER|TRUNCATE|WITH\b|MERGE|DROP)", q["sql"], re.I)])
        self.assertTrue(d.confidencial)
        self.assertEqual(self.client.post(reverse("documentos:anular", args=[d.pk]),
                                          {"motivo": "No se permite"}).status_code, 302)
        d.refresh_from_db()
        self.assertEqual(d.estado, "ACTIVO")

    def test_tenant_cruzado_todas_las_rutas(self):
        otro = get_user_model().objects.create_superuser("otro-gh", "otro@example.test", "synthetic")
        otra = empresa_de_prueba(otro, "Empresa distinta")
        ajeno = empleado_prueba(otra)
        registro = caso(otra, ajeno)
        s = self.preparar(entrada(self.emp, "LABORAL"))
        self.emitir(s)
        self.assertEqual(self.client.get(self.centro + f"?empleado={ajeno.pk}").status_code, 404)
        res = self.client.post(self.centro, entrada(self.emp, "CONTRATO", registro))
        self.assertEqual(res.status_code, 200)
        self.assertIn("contrato", res.context["form"].errors)
        self.assertFalse(SolicitudDocumentoRRHH.objects.filter(contrato=registro).exists())
        self.assertEqual(self.client.post(reverse("rrhh:configurar_firma_gh"),
                                         {"encargado": ajeno.pk, "cargo": "Inyección"}).status_code, 200)
        self.conf.refresh_from_db()
        self.assertEqual(self.conf.encargado, self.gh)
        self.client.force_login(otro)
        for path in [self.ruta(s), self.centro + f"?solicitud={s.pk}", s.documento.archivo.url,
                     reverse("documentos:descargar", args=[s.documento_id])]:
            with self.subTest(path=path):
                self.assertIn(self.client.get(path).status_code, [403, 404])
        self.assertEqual(self.client.post(self.ruta(s)).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.ruta(s)).status_code, 302)

    def test_plantilla_no_suplanta_ni_procesa_markup(self):
        pl = PlantillaDocumentoRRHH.objects.create(
            empresa=self.empresa, tipo="LABORAL", encabezado="Referencia · {{codigo_empleado}}",
            cuerpo="Complemento de la entidad: {{empleado}}\nSegundo párrafo", pie="Pie de control",
            firmante="Otro firmante", cargo_firmante="Representante",
        )
        self.emp.nombres = "María & Sol <Fin> D'Ávila"
        self.emp.save()
        s = self.preparar(entrada(self.emp, "LABORAL"))
        cadena = self.emitir(s)
        self.assertIn("María & Sol <Fin> D'Ávila", cadena)
        self.assertNotIn("Otro firmante", cadena)
        self.assertIn("Pie de control", cadena)
        self.assertIn("Referencia", cadena)
        self.assertIn("Segundo párrafo", cadena)
        pl.cuerpo = "{{usuario_conectado_no_permitido}}"
        pl.save()
        b = self.preparar(entrada(self.emp, "LABORAL"))
        self.assertTrue(b.snapshot["documental"]["alertas"])
        self.assertEqual(self.client.post(self.ruta(b), {"revision": b.snapshot["huella"]}).status_code, 409)
        self.assertEqual(self.client.get(self.ruta(s)).status_code, 200)

    def test_designacion_y_datos_obsoletos(self):
        self.conf.delete()
        s = self.preparar(entrada(self.emp, "LABORAL"))
        self.bloquea(s)
        self.assertEqual(self.client.post(reverse("rrhh:configurar_firma_gh"),
                                         {"encargado": self.gh.pk, "cargo": "Encargada GH"}).status_code, 302)
        doc = self.preparar(entrada(self.emp, "LABORAL"))
        self.emp.nombres = "Corrección del expediente"
        self.emp.save()
        self.assertEqual(self.client.post(self.ruta(doc), {"revision": doc.snapshot["huella"]}).status_code, 409)
        self.assertNotIn(self.emp.nombres, self.client.get(self.centro + f"?solicitud={doc.pk}").context["contenido"]["empleado"]["nombre"])
        self.assertFalse(Documento.objects.exists())

    def test_bancaria_y_consular_desde_expediente(self):
        bank = EntidadFinancieraRRHH.objects.create(empresa=self.empresa, codigo="B", nombre="Banco del Ensayo")
        carta = self.preparar(dict(entrada(self.emp, "BANCARIA"), entidad_financiera=bank.pk,
                                   proposito="Apertura solicitada"))
        texto = self.emitir(carta)
        self.assertIn(bank.nombre, texto)
        self.assertIn("Apertura solicitada", texto)
        self.assertNotIn("84,000", texto)
        otro = self.preparar(dict(entrada(self.emp, "CONSULAR"), destinatario="Consulado de prueba",
                                 pais_destino="Costa Rica", proposito="Estudios"))
        c = self.emitir(otro)
        self.assertIn("Costa Rica", c)
        self.assertIn("Consulado de prueba", c)

    def test_contrato_requiere_poder_empresa_aunque_haya_gh(self):
        self.empresa.firmante_predeterminado = ""
        self.empresa.save()
        c = caso(self.empresa, self.emp)
        self.bloquea(self.preparar(entrada(self.emp, "CONTRATO", c)))
        self.assertFalse(c.firmado)
        c.refresh_from_db()
        self.assertFalse(c.firmado)

    def test_huellas_y_testigos(self):
        c = caso(self.empresa, self.emp)
        datos = dict(entrada(self.emp, "CONTRATO", c), parte_huellas="EMPLEADO",
                     testigo_uno="Luz Melo · PA-014", testigo_dos="")
        self.bloquea(self.preparar(datos))
        s = self.preparar(dict(datos, testigo_dos="Pablo Vega · PX-070"))
        t = self.emitir(s)
        self.assertIn("Pablo Vega", t)
        self.assertIn("Luz Melo", t)
        self.assertIn("Huella", t)


class CatalogoYSeguridad(EntornoGH, TestCase):
    def lector_documental(self, nombre, *, emite=False):
        from django.contrib.auth.models import Permission
        user = get_user_model().objects.create_user(nombre, nombre + "@example.test", "synthetic")
        permisos = [("rrhh", "view_empleado"), ("nomina", "view_plantilladocumentorrhh"),
                    ("documentos", "view_documento")]
        if emite:
            permisos += [("rrhh", "add_solicituddocumentorrhh"),
                         ("rrhh", "change_solicituddocumentorrhh"), ("documentos", "add_documento")]
        for app, codigo in permisos:
            user.user_permissions.add(Permission.objects.get(content_type__app_label=app, codename=codigo))
        return user

    @contextmanager
    def sesion_lector(self, user):
        from unittest.mock import patch
        self.client.force_login(user)
        with patch("rrhh.access.empresa_operativa_usuario", return_value=self.empresa), \
             patch("rrhh.access.estado_acceso_modulo_request", return_value=(True, True)):
            yield

    def test_original_confidencial_no_se_filtra_por_html_historial_o_reintento(self):
        secreto = "FINALIDAD RESERVADA SOLO DEL EMISOR GH"
        s = self.preparar(dict(entrada(self.emp, "LABORAL"), proposito=secreto))
        self.emitir(s)
        lector = self.lector_documental("lector-ajeno-mismo-tenant")
        with self.sesion_lector(lector):
            for path in (self.centro + f"?solicitud={s.pk}", self.ruta(s)):
                for metodo in ("get", "head"):
                    with self.subTest(path=path, metodo=metodo):
                        response = getattr(self.client, metodo)(path)
                        self.assertEqual(response.status_code, 404)
                        self.assertNotIn(secreto.encode(), response.content)
            # La respuesta idempotente tampoco permite alcanzar el original ajeno.
            self.assertEqual(self.client.post(self.ruta(s), {"revision": s.snapshot["huella"]}).status_code, 404)
            historial = self.client.get(self.centro)
            self.assertEqual(historial.status_code, 200)
            self.assertEqual(historial.context["recientes"].paginator.count, 0)
            self.assertNotContains(historial, s.numero)
            self.assertNotContains(historial, secreto)
        self.assertEqual(Documento.objects.count(), 1)
        s.refresh_from_db()
        self.assertEqual(s.estado, "GENERADO")

    def test_creador_no_superusuario_puede_consultar_y_reintentar_su_original(self):
        creador = self.lector_documental("creador-documental", emite=True)
        self.assertFalse(creador.is_superuser)
        with self.sesion_lector(creador):
            s = self.preparar(entrada(self.emp, "LABORAL"))
            self.emitir(s)
            self.assertEqual(s.documento.creado_por_id, creador.pk)
            original = self.client.get(self.ruta(s)).content
            self.assertContains(self.client.get(self.centro + f"?solicitud={s.pk}"), s.numero)
            self.assertContains(self.client.get(self.centro), s.numero)
            self.assertEqual(self.client.post(self.ruta(s), {"revision": s.snapshot["huella"]}).status_code, 302)
            self.assertEqual(self.client.get(self.ruta(s)).content, original)
        self.assertEqual(Documento.objects.count(), 1)

    def test_revocacion_documental_oculta_original_del_creador_en_html_e_historial(self):
        from django.contrib.auth.models import Permission
        creador = self.lector_documental("creador-revocado", emite=True)
        with self.sesion_lector(creador):
            s = self.preparar(entrada(self.emp, "LABORAL"))
            self.emitir(s)
        creador.user_permissions.remove(Permission.objects.get(
            content_type__app_label="documentos", codename="view_documento"))
        with self.sesion_lector(creador):
            for path in (self.centro + f"?solicitud={s.pk}", self.ruta(s)):
                self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(self.client.post(self.ruta(s), {"revision": s.snapshot["huella"]}).status_code, 404)
            historial = self.client.get(self.centro)
            self.assertEqual(historial.context["recientes"].paginator.count, 0)
            self.assertNotContains(historial, s.numero)
        self.assertEqual(Documento.objects.count(), 1)

    def test_constancias_sin_fuente_se_guardan_como_borrador_sin_emitir(self):
        for tipo in ("VACACIONES", "LICENCIA", "CAPACITACION"):
            with self.subTest(tipo=tipo):
                s = self.preparar(entrada(self.emp, tipo))
                self.assertEqual(s.estado, "BORRADOR")
                self.assertIsNone(s.documento_id)
                self.assertTrue(s.snapshot["documental"]["alertas"])
                pdf = self.client.get(self.ruta(s))
                self.assertEqual(pdf.status_code, 200)
                self.assertIn("BORRADOR", pdf_texto(pdf.content))
                self.assertEqual(self.client.post(self.ruta(s), {"revision": s.snapshot["huella"]}).status_code, 409)
        self.assertEqual(SolicitudDocumentoRRHH.objects.count(), 3)
        self.assertFalse(Documento.objects.exists())

    def test_identificador_de_fuente_ajena_conserva_denegacion_404(self):
        from django.http import Http404
        from .documentos_gh import componer
        from .models import Capacitacion, LicenciaEmpleado, ParticipacionCapacitacion, SolicitudVacacion
        otro_usuario = get_user_model().objects.create_user("fuente-otra-empresa")
        otra_empresa = empresa_de_prueba(otro_usuario, "Otra empresa de fuentes")
        otra_persona = empleado_prueba(otra_empresa, "AJENO-01")
        hoy = timezone.localdate()
        for empresa, persona in ((self.empresa, self.gh), (otra_empresa, otra_persona)):
            parametros = dict(empresa=empresa, empleado=persona, desde=hoy, hasta=hoy, estado="APROBADA")
            vacaciones = SolicitudVacacion.objects.create(**parametros, dias=1)
            licencia = LicenciaEmpleado.objects.create(**parametros, tipo="Permiso ordinario")
            curso = Capacitacion.objects.create(empresa=empresa, nombre="Curso ajeno", institucion="Escuela",
                                               inicio=hoy, fin=hoy)
            participacion = ParticipacionCapacitacion.objects.create(capacitacion=curso, empleado=persona,
                                                                    resultado="ASISTIÓ")
            for tipo, clave, fuente in (("VACACIONES", "aprobacion", vacaciones),
                                       ("LICENCIA", "aprobacion", licencia),
                                       ("CAPACITACION", "curso", participacion)):
                with self.subTest(tipo=tipo, empresa=empresa.pk):
                    s = self.preparar(entrada(self.emp, tipo))
                    # Un identificador presente e indebido nunca se trata como dato ausente.
                    s.preparacion[clave] = fuente.pk
                    s.save(update_fields=["preparacion"])
                    with self.assertRaises(Http404):
                        componer(s, self.empresa)
                    self.assertEqual(self.client.post(self.ruta(s), {"revision": s.snapshot["huella"]}).status_code, 404)
        self.assertFalse(Documento.objects.exists())

    def test_historico_sin_snapshot_y_solicitud_de_preparacion(self):
        for estado in ("GENERADO", "BORRADOR"):
            s = SolicitudDocumentoRRHH.objects.create(
                empleado=self.emp, empresa=self.empresa, tipo="LABORAL", estado=estado,
                numero="H-" + estado, snapshot={"centro": "Registro anterior"},
            )
            self.assertEqual(self.client.get(self.ruta(s)).status_code, 409)
            self.assertEqual(self.client.post(self.ruta(s), {"revision": "prueba"}).status_code, 409)
            self.assertContains(self.client.get(self.centro + f"?solicitud={s.pk}"),
                                "No se reconstruye un original")
        self.assertFalse(Documento.objects.exists())
        for tipo in ("ADENDA", "SERVICIOS", "INEXISTENTE"):
            self.assertEqual(self.client.post(self.centro, entrada(self.emp, tipo)).status_code, 403)

    def test_vacaciones_y_licencia_con_origen_no_con_aprobacion_declarada(self):
        from auditoria.models import EventoAuditoria
        from auditoria.services import registrar_evento
        from .models import SolicitudVacacion, LicenciaEmpleado
        hoy = timezone.localdate()
        for tipo in ("VACACIONES", "LICENCIA"):
            params=dict(empresa=self.empresa, empleado=self.emp, desde=hoy, hasta=hoy+timedelta(days=3),
                        estado="APROBADA")
            if tipo == "VACACIONES":
                obj = SolicitudVacacion.objects.create(**params, dias=4)
            else:
                obj = LicenciaEmpleado.objects.create(**params, tipo="Permiso ordinario",
                                                      motivo="Detalle que no se debe revelar")
            d = dict(entrada(self.emp, tipo), aprobacion=obj.pk)
            bloqueada = self.preparar(d)
            self.assertTrue(bloqueada.snapshot["documental"]["alertas"])
            registrar_evento(empresa=self.empresa, usuario=self.actor, objeto=obj, modulo="rrhh",
                             accion=EventoAuditoria.Accion.CAMBIAR_ESTADO, descripcion="Control de prueba",
                             datos_anteriores={"estado":"ENVIADA"}, datos_nuevos={"estado":"APROBADA"})
            autorizada = self.preparar(d)
            texto = self.emitir(autorizada)
            self.assertNotIn("Detalle que no se debe revelar", texto)
            revocada = self.preparar(d)
            obj.estado = "ANULADA"
            obj.save()
            self.assertEqual(self.client.post(self.ruta(revocada), {"revision":revocada.snapshot["huella"]}).status_code, 409)
            self.assertEqual(self.client.get(self.ruta(autorizada)).status_code, 200)

    def test_privilegio_lectura_no_prepara_no_emite_ni_asigna(self):
        from django.contrib.auth.models import Permission
        from unittest.mock import patch
        user = get_user_model().objects.create_user("solo-gh", "datos@example.test", "synthetic")
        for codigo in ("view_empleado", "view_plantilladocumentorrhh"):
            user.user_permissions.add(Permission.objects.get(codename=codigo))
        s = self.preparar(entrada(self.emp, "LABORAL"))
        self.client.force_login(user)
        with patch("rrhh.access.empresa_operativa_usuario",return_value=self.empresa), \
             patch("rrhh.access.estado_acceso_modulo_request",return_value=(True,True)):
            self.assertEqual(self.client.get(self.ruta(s)).status_code, 200)
            self.assertEqual(self.client.post(self.centro, entrada(self.emp, "LABORAL")).status_code, 403)
            self.assertEqual(self.client.post(self.ruta(s), {"revision":s.snapshot["huella"]}).status_code, 403)
            self.assertEqual(self.client.get(self.centro+f"?solicitud={s.pk}&editar=1").status_code, 403)
            self.assertEqual(self.client.post(reverse("rrhh:configurar_firma_gh")).status_code, 403)
            self.assertEqual(self.client.get(self.centro+"?empleado="+str(self.emp.pk)+"&tipo=REGALIA").status_code, 403)
            self.assertEqual(self.client.get(self.centro+"?empleado="+str(self.emp.pk)+"&tipo=TEMPORAL").status_code, 403)
        self.assertFalse(Documento.objects.exists())

    def test_original_inmutable_en_administracion_y_solicitud(self):
        from django.contrib import admin
        from django.core.exceptions import ValidationError

        s = self.preparar(entrada(self.emp, "LABORAL"))
        self.emitir(s)
        req = self.client.get(self.centro).wsgi_request
        registro = admin.site._registry[Documento]
        self.assertFalse(registro.has_change_permission(req, s.documento))
        self.assertFalse(registro.has_delete_permission(req, s.documento))
        s.estado = "BORRADOR"
        with self.assertRaises(ValidationError):
            s.save()
        s.refresh_from_db()
        self.assertEqual(s.estado, "GENERADO")

    def test_lectura_y_revocacion_sin_abrir_el_archivo(self):
        from unittest.mock import patch
        s = self.preparar(entrada(self.emp,"LABORAL"))
        self.emitir(s)
        doc = s.documento
        paths = [self.centro + f"?solicitud={s.pk}", self.ruta(s), doc.archivo.url,
                 reverse("documentos:descargar", args=[doc.pk])]
        from rrhh import emision_gh
        for denegado in ("documentos.view_documento", "nomina.view_plantilladocumentorrhh"):
            with patch.object(emision_gh, "permitir", side_effect=lambda r,*p: denegado not in p), \
                 patch.object(doc.archivo.storage, "open", side_effect=AssertionError("Lectura prematura")):
                for path in paths:
                    self.assertIn(self.client.get(path).status_code, (403,404))

    def test_plantilla_hash_sensible_a_pie_y_vista_previa_sin_variables(self):
        plantilla = PlantillaDocumentoRRHH.objects.create(empresa=self.empresa, tipo="LABORAL",
                                                         cuerpo="Texto adicional revisado.")
        s = self.preparar(entrada(self.emp,"LABORAL"))
        self.assertNotIn("{{", pdf_texto(self.client.get(self.ruta(s)).content))
        preview = self.client.get(self.centro+f"?solicitud={s.pk}")
        self.assertContains(preview, "Texto adicional revisado.")
        plantilla.pie = "Pie nuevo"
        plantilla.save()
        self.assertEqual(self.client.post(self.ruta(s), {"revision":s.snapshot["huella"]}).status_code, 409)
        self.assertFalse(Documento.objects.exists())

    def test_curso_tipo_y_mision_impiden_certificar_un_hecho_ajeno(self):
        from .models import ParticipacionCapacitacion, Capacitacion
        hoy = timezone.localdate()
        act = Capacitacion.objects.create(empresa=self.empresa, nombre="Taller",
                    institucion="Escuela de prueba", inicio=hoy, fin=hoy)
        participacion = ParticipacionCapacitacion.objects.create(capacitacion=act, empleado=self.emp, resultado="")
        s = self.preparar(dict(entrada(self.emp, "CAPACITACION"), curso=participacion.pk))
        self.assertTrue(s.snapshot["documental"]["alertas"])
        participacion.resultado = "ASISTIÓ"
        participacion.save()
        t = self.preparar(dict(entrada(self.emp,"CAPACITACION"), curso=participacion.pk))
        self.assertIn("Taller",self.emitir(t))
        self.assertTrue(self.preparar(entrada(self.emp, "CONSULAR")).snapshot["documental"]["alertas"])
        self.assertEqual(self.client.post(self.centro, dict(entrada(self.gh,"CAPACITACION"),curso=participacion.pk)).status_code, 200)
        self.assertFalse(self.gh.solicitudes_documentos.exists())

    def test_cambio_de_tipo_y_campos_manipulados(self):
        s = self.preparar(entrada(self.emp,"LABORAL"))
        self.assertEqual(self.client.get(self.ruta(s).replace("LABORAL", "REGALIA")).status_code, 404)
        self.assertEqual(self.client.get(self.centro+"?empleado=-72").status_code,404)
        self.assertEqual(self.client.get(self.centro+"?solicitud=1e4").status_code,404)
        self.assertEqual(self.client.post(self.ruta(s), {"revision":"alterado"}).status_code,409)
        self.assertEqual(self.client.post(self.centro, dict(entrada(self.emp,"LABORAL"), representante_nombre="Falso",
                                                         empresa=self.empresa.pk, estado="GENERADO")).status_code,302)
        actual = SolicitudDocumentoRRHH.objects.order_by("-pk").first()
        self.assertEqual(actual.estado,"BORRADOR")
        self.assertNotIn("Falso",json.dumps(actual.snapshot))
        self.assertEqual(SolicitudDocumentoRRHH.objects.filter(version=1).count(), 1)

    def test_csrf_obligatorio_para_preparar_y_emitir(self):
        s = self.preparar(entrada(self.emp,"LABORAL"))
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.actor)
        self.assertEqual(c.post(self.centro,entrada(self.emp,"LABORAL")).status_code,403)
        self.assertEqual(c.post(self.ruta(s),{"revision":s.snapshot["huella"]}).status_code,403)
        self.assertFalse(Documento.objects.exists())


class EmisionParalelaTests(EntornoGH, TransactionTestCase):
    def test_emision_solicitud_bloqueo_postgresql(self):
        if connection.vendor != "postgresql":
            self.skipTest("La prueba de bloqueo real requiere PostgreSQL.")
        solicitud = self.preparar(entrada(self.emp, "LABORAL"))
        url = self.ruta(solicitud)
        clientes = [Client(), Client()]
        for client in clientes:
            client.force_login(self.actor)
        juntos = Barrier(2)

        def enviar(cliente):
            connections.close_all()
            try:
                juntos.wait(timeout=8)
                return cliente.post(url, {"revision": solicitud.snapshot["huella"]}).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            estados = list(pool.map(enviar, clientes))
        self.assertEqual(estados, [302, 302])
        solicitud.refresh_from_db()
        self.assertEqual(Documento.objects.count(), 1)
        self.assertEqual(SolicitudDocumentoRRHH.objects.filter(documento__isnull=False).count(), 1)
        self.assertTrue(solicitud.documento_id)
