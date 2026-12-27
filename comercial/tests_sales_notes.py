from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
import hashlib
import tempfile

from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from pypdf import PdfReader

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.o2c_full import emitir_nota_venta
from comercial.application.note_cancellation import autorizar_anulacion_nota, ejecutar_anulacion_nota, solicitar_anulacion_nota
from comercial.models import (
    CesionFactoring, Cliente, CuentaPorCobrar, DetalleFacturaVenta, FacturaVenta,
    MovimientoCxC, NotaCreditoVenta, NotaDebitoVenta, SolicitudAnulacionNotaVenta,
)
from conduces.models import ComprobanteFiscal, Empresa
from contabilidad.models import AsientoContable, CuentaContable, DiarioContable, PeriodoContable, PlanCuenta, ReglaContabilizacion, ReversionContable
from core.application.operation_context import OperationContext
from comercial.application.financial_integration import emitir_nota_credito_integrada
from auditoria.models import EventoAuditoria


class SalesNotesTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user=User.objects.create_superuser("notes-owner","notes@example.invalid","x")
        cls.other_user=User.objects.create_superuser("notes-other","other@example.invalid","x")
        cls.approver=User.objects.create_user("notes-approver",password="x")
        cls.executor=User.objects.create_user("notes-executor",password="x")
        cls.empresa=Empresa.objects.create(usuario=cls.user,nombre="Panadería Fiscal",rnc="101000001")
        cls.other=Empresa.objects.create(usuario=cls.other_user,nombre="Otra empresa")
        moneda=Moneda.objects.create(codigo="DOP",nombre="Peso dominicano",simbolo="RD$")
        cls.me=MonedaEmpresa.objects.create(empresa=cls.empresa,moneda=moneda,es_base=True)
        cls.ome=MonedaEmpresa.objects.create(empresa=cls.other,moneda=moneda,es_base=True)
        cls.cliente=Cliente.objects.create(empresa=cls.empresa,codigo="CLI-NOT",tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,nombre_comercial="Institución pública",condicion_pago=Cliente.CondicionPago.CREDITO,moneda_comercial=cls.me,creado_por=cls.user)
        cls.other_client=Cliente.objects.create(empresa=cls.other,codigo="CLI-OTHER",tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,nombre_comercial="Otro",condicion_pago=Cliente.CondicionPago.CREDITO,moneda_comercial=cls.ome,creado_por=cls.other_user)
        plan=PlanCuenta.objects.create(empresa=cls.empresa,codigo="NOTAS",nombre="Plan notas",creado_por=cls.user)
        CuentaContable.objects.create(empresa=cls.empresa,plan=plan,codigo="1201-N",nombre="CxC notas",tipo="ACTIVO",naturaleza="DEBITO",creado_por=cls.user)
        CuentaContable.objects.create(empresa=cls.empresa,plan=plan,codigo="4101-N",nombre="Ingreso notas",tipo="INGRESO",naturaleza="CREDITO",creado_por=cls.user)
        hoy=date.today();PeriodoContable.objects.create(empresa=cls.empresa,anio=hoy.year,mes=hoy.month,fecha_inicio=hoy.replace(day=1),fecha_fin=hoy.replace(day=monthrange(hoy.year,hoy.month)[1]),creado_por=cls.user);DiarioContable.objects.create(empresa=cls.empresa,codigo="GENERAL",nombre="General",creado_por=cls.user)
        for evento in ("NOTA_CREDITO_VENTA","NOTA_DEBITO_VENTA"):ReglaContabilizacion.objects.create(empresa=cls.empresa,evento=evento,configuracion={"debito":"4101-N" if evento=="NOTA_CREDITO_VENTA" else "1201-N","credito":"1201-N" if evento=="NOTA_CREDITO_VENTA" else "4101-N"},creado_por=cls.user)
        cls.approver.user_permissions.add(Permission.objects.get(codename="autorizar_anulacion_nota"))
        cls.executor.user_permissions.add(Permission.objects.get(codename="ejecutar_anulacion_nota"),Permission.objects.get(codename="contabilizar_asiento"))

    def setUp(self):
        self.ctx=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente=self._testMethodName)

    def factura(self, *, numero="FV-1", ncf="B1500000001", empresa=None, cliente=None, moneda=None):
        empresa=empresa or self.empresa;cliente=cliente or self.cliente;moneda=moneda or self.me
        f=FacturaVenta.objects.create(empresa=empresa,numero=numero,cliente=cliente,moneda=moneda,fecha=date.today(),vence_el=date.today()+timedelta(days=30),ncf=ncf,estado="EMITIDA",subtotal=Decimal("1000"),impuesto=Decimal("180"),total=Decimal("1180"),creado_por=self.user)
        d=DetalleFacturaVenta.objects.create(factura=f,descripcion="Pan fortificado",cantidad=Decimal("10"),precio=Decimal("100"),impuesto=Decimal("180"),total=Decimal("1180"))
        CuentaPorCobrar.objects.create(empresa=empresa,factura=f,cliente=cliente,moneda=moneda,fecha_emision=f.fecha,fecha_vencimiento=f.vence_el,monto_original=f.total,saldo=f.total,creado_por=self.user)
        return f,d

    def comprobante(self,tipo,ncf):
        return ComprobanteFiscal.objects.create(empresa=self.empresa,tipo=tipo,ncf=ncf,fecha_validez=date.today()+timedelta(days=30))

    def test_credito_gubernamental_calcula_linea_y_reserva_b04(self):
        f,d=self.factura();cf=self.comprobante("B04","B0400000001")
        nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Devolución parcial",modalidad="GUBERNAMENTAL",lineas=[{"detalle_id":d.pk,"cantidad":"5"}])
        self.assertEqual((nota.subtotal_gravado,nota.impuesto,nota.total),(Decimal("500.00"),Decimal("90.00"),Decimal("590.00")))
        self.assertEqual((nota.ncf,nota.ncf_modificado,nota.comprobante_id),(cf.ncf,f.ncf,cf.pk));cf.refresh_from_db();self.assertTrue(cf.usado)
        f.cuenta_cobrar.refresh_from_db();self.assertEqual(f.cuenta_cobrar.saldo,Decimal("590.00"));self.assertTrue(MovimientoCxC.objects.filter(cuenta=f.cuenta_cobrar,tipo="NOTA_CREDITO").exists())

    def _verificar_limite_electronico(self, tipo, serie):
        factura, detalle = self.factura(ncf="E310000000001")
        fiscal = self.comprobante(serie, serie + "0000000001")
        saldo = factura.cuenta_cobrar.saldo
        valores = dict(context=self.ctx, tipo=tipo, factura_id=factura.pk,
                       motivo="Prueba sin transmisión",
                       lineas=[{"detalle_id": detalle.pk, "cantidad": "1"}])
        # El mismo contrato se exige en el servicio, sin depender del formulario.
        with self.assertRaisesMessage(ValidationError, "borrador"):
            emitir_nota_venta(**valores)
        with self.assertRaisesMessage(ValidationError, "borrador"):
            emitir_nota_venta(context=self.ctx, tipo=tipo, factura_id=factura.pk,
                              monto="118", motivo="Legado", ncf=fiscal.ncf)
        fiscal.refresh_from_db()
        factura.cuenta_cobrar.refresh_from_db()
        self.assertFalse(fiscal.usado)
        self.assertEqual(factura.cuenta_cobrar.saldo, saldo)
        self.assertFalse(MovimientoCxC.objects.filter(cuenta=factura.cuenta_cobrar).exists())
        for modelo in (NotaCreditoVenta, NotaDebitoVenta):
            self.assertFalse(modelo.objects.filter(factura=factura).exists())

    def test_debito_electronico_no_consume_e33_ni_aumenta_cxc(self):
        self._verificar_limite_electronico("DEBITO", "E33")

    def test_credito_electronico_no_consume_e34_ni_reduce_cxc(self):
        self._verificar_limite_electronico("CREDITO", "E34")

    def test_comercial_sin_factura_fiscal_no_inventa_ncf(self):
        f,d=self.factura(ncf="")
        nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste comercial",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        self.assertEqual((nota.modalidad,nota.ncf,nota.ncf_modificado),("COMERCIAL","",""))

    def test_gubernamental_exige_ncf_original(self):
        f,d=self.factura(ncf="")
        with self.assertRaisesMessage(ValidationError,"NCF original"):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",modalidad="GUBERNAMENTAL",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])

    def test_fiscal_exige_secuencia_disponible(self):
        f,d=self.factura()
        with self.assertRaisesMessage(ValidationError,"B04"):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])

    def test_ncf_vencido_no_se_reserva(self):
        f,d=self.factura();vencido=ComprobanteFiscal.objects.create(empresa=self.empresa,tipo="B04",ncf="B0400000000",fecha_validez=date.today()-timedelta(days=1));vigente=self.comprobante("B04","B0400000001")
        nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        vencido.refresh_from_db();self.assertFalse(vencido.usado);self.assertEqual(nota.comprobante_id,vigente.pk)

    def test_cantidad_no_puede_exceder_factura(self):
        f,d=self.factura();self.comprobante("B04","B0400000001")
        with self.assertRaisesMessage(ValidationError,"cantidad"):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"11"}])

    def test_detalle_de_otra_factura_es_rechazado(self):
        f,_=self.factura(numero="FV-1");_,otro=self.factura(numero="FV-2",ncf="B1500000002");self.comprobante("B04","B0400000001")
        with self.assertRaisesMessage(ValidationError,"Producto"):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":otro.pk,"cantidad":"1"}])

    def test_factura_de_otra_empresa_no_es_accesible(self):
        f,d=self.factura(empresa=self.other,cliente=self.other_client,moneda=self.ome,ncf="",numero="OTRA")
        with self.assertRaises(FacturaVenta.DoesNotExist):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])

    def test_solicitud_repetida_es_idempotente(self):
        f,d=self.factura();self.comprobante("B04","B0400000001");args=dict(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Una sola vez",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        a=emitir_nota_venta(**args);b=emitir_nota_venta(**args);self.assertEqual(a.pk,b.pk);self.assertEqual(NotaCreditoVenta.objects.count(),1);f.cuenta_cobrar.refresh_from_db();self.assertEqual(f.cuenta_cobrar.saldo,Decimal("1062.00"))

    def test_dos_operaciones_iguales_con_claves_distintas_crean_dos_notas(self):
        f,_=self.factura(ncf="")
        primera=emitir_nota_credito_integrada(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="ajuste-1"),factura_id=f.pk,monto=Decimal("100"),motivo="Mismo ajuste")
        segunda=emitir_nota_credito_integrada(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="ajuste-2"),factura_id=f.pk,monto=Decimal("100"),motivo="Mismo ajuste")
        self.assertNotEqual(primera["nota_id"],segunda["nota_id"])
        self.assertEqual(NotaCreditoVenta.objects.filter(factura=f).count(),2)

    def test_factura_con_factoring_activo_no_admite_nota(self):
        f,d=self.factura(ncf="")
        CesionFactoring.objects.create(empresa=self.empresa,numero="FACT-1",cuenta=f.cuenta_cobrar,factor="Factor",porcentaje_anticipo=Decimal("80"),monto_cedido=Decimal("500"),creado_por=self.user)
        with self.assertRaisesMessage(ValidationError,"factoring activa"):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])

    def test_factura_anulada_no_admite_nota(self):
        f,d=self.factura(ncf="");f.estado="ANULADA";f.save(update_fields=["estado"])
        with self.assertRaisesMessage(ValidationError,"no admite notas"):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])

    def test_error_contable_revierte_nota_y_cxc(self):
        f,d=self.factura(ncf="");saldo_inicial=f.cuenta_cobrar.saldo
        ReglaContabilizacion.objects.filter(empresa=self.empresa,evento="NOTA_CREDITO_VENTA").delete()
        with self.assertRaises(ValidationError):
            emitir_nota_credito_integrada(context=self.ctx,factura_id=f.pk,motivo="Falla contable",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        f.cuenta_cobrar.refresh_from_db()
        self.assertEqual(f.cuenta_cobrar.saldo,saldo_inicial)
        self.assertFalse(NotaCreditoVenta.objects.filter(factura=f).exists())
        self.assertFalse(MovimientoCxC.objects.filter(cuenta=f.cuenta_cobrar,tipo="NOTA_CREDITO").exists())

    def test_credito_sobre_factura_parcialmente_pagada_reduce_saldo(self):
        f,d=self.factura();f.cuenta_cobrar.saldo=Decimal("500");f.cuenta_cobrar.estado="PARCIAL";f.cuenta_cobrar.save();self.comprobante("B04","B0400000001")
        emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Crédito parcial",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);f.cuenta_cobrar.refresh_from_db();self.assertEqual(f.cuenta_cobrar.saldo,Decimal("382.00"))

    def test_credito_sobre_factura_totalmente_pagada_se_rechaza(self):
        f,d=self.factura();f.cuenta_cobrar.saldo=0;f.cuenta_cobrar.estado="COBRADA";f.cuenta_cobrar.save()
        with self.assertRaisesMessage(ValidationError,"excede el saldo"):
            emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Reembolso requerido",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])

    def test_debito_sobre_factura_pagada_reabre_cxc(self):
        f,d=self.factura();f.cuenta_cobrar.saldo=0;f.cuenta_cobrar.estado="COBRADA";f.cuenta_cobrar.save();self.comprobante("B03","B0300000001")
        emitir_nota_venta(context=self.ctx,tipo="DEBITO",factura_id=f.pk,motivo="Cargo posterior",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);f.cuenta_cobrar.refresh_from_db();self.assertEqual((f.cuenta_cobrar.saldo,f.cuenta_cobrar.estado),(Decimal("118.00"),"PENDIENTE"))

    def test_listado_detalle_y_pdf_respetan_tenant(self):
        f,d=self.factura(ncf="");nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="PDF",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("comercial:notas_lista",args=["credito"])).status_code,200)
        self.assertEqual(self.client.get(reverse("comercial:nota_detalle",args=["credito",nota.pk])).status_code,200)
        pdf=self.client.get(reverse("comercial:nota_pdf",args=["credito",nota.pk]));self.assertEqual((pdf.status_code,pdf["Content-Type"]),(200,"application/pdf"));self.assertTrue(pdf.content.startswith(b"%PDF"))
        otro,_=self.factura(empresa=self.other,cliente=self.other_client,moneda=self.ome,ncf="",numero="OTRA");otra=NotaCreditoVenta.objects.create(empresa=self.other,numero="NC-X",factura=otro,motivo="X",total=1,creado_por=self.other_user)
        self.assertEqual(self.client.get(reverse("comercial:nota_detalle",args=["credito",otra.pk])).status_code,404)

    def test_pdf_gubernamental_refleja_formato_fiscal_de_referencia(self):
        self.cliente.razon_social="Instituto Nacional de Bienestar Estudiantil";self.cliente.rnc_cedula="401505614";self.cliente.save(update_fields=["razon_social","rnc_cedula"])
        f,d=self.factura();self.comprobante("B04","B0400000001")
        nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste gubernamental",modalidad="GUBERNAMENTAL",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        self.client.force_login(self.user);response=self.client.get(reverse("comercial:nota_pdf",args=["credito",nota.pk]))
        texto="\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(response.content)).pages)
        for esperado in ("NOTA DE CR","GUBERNAMENTAL","LIDO HASTA","Modificaci","CLIENTE:","RNC:","PRECIO SIN ITBIS","SUB-TOTAL PRODUCTOS EXENTOS","SUB-TOTAL PRODUCTOS GRAVADOS","FIRMA Y SELLO DE LA EMPRESA"):
            self.assertIn(esperado,texto)
        self.assertIn("B0400000001",texto);self.assertIn(f.ncf,texto);self.assertIn("401505614",texto)
        for dato_interno in (nota.numero, f.numero, "Ajuste gubernamental"):
            self.assertNotIn(dato_interno,texto)
        self.assertEqual((nota.factura_id,nota.motivo),(f.pk,"Ajuste gubernamental"))
        self.assertNotIn("no constituye",texto);self.assertNotIn("E33/E34",texto);self.assertNotIn("QR",texto)

    def test_pdf_gubernamental_debito_conserva_datos_internos_fuera_del_diseno(self):
        f,d=self.factura(numero="FV-GOB-2026-002",ncf="B0100000123");self.comprobante("B03","B0300000001")
        motivo="Cargo por diferencia documentada en el despacho institucional original"
        nota=emitir_nota_venta(context=self.ctx,tipo="DEBITO",factura_id=f.pk,motivo=motivo,modalidad="GUBERNAMENTAL",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        self.client.force_login(self.user);response=self.client.get(reverse("comercial:nota_pdf",args=["debito",nota.pk]))
        reader=PdfReader(BytesIO(response.content));texto="\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertEqual(len(reader.pages),1)
        for esperado in ("NOTA DE D", "GUBERNAMENTAL", f.ncf, "B0300000001"):
            self.assertIn(esperado,texto)
        for dato_interno in (nota.numero,f.numero,motivo):self.assertNotIn(dato_interno,texto)
        self.assertEqual((nota.factura_id,nota.motivo),(f.pk,motivo))

    def test_pdf_tradicional_comercial_credito_y_debito_usan_diseno_aprobado(self):
        self.client.force_login(self.user)
        casos=(("CREDITO","B04","B0400000001","FV-COM-NC","B0100000201"),("DEBITO","B03","B0300000001","FV-COM-ND","B0100000202"))
        for indice,(tipo,tipo_ncf,ncf,numero_factura,ncf_factura) in enumerate(casos,1):
            f,d=self.factura(numero=numero_factura,ncf=ncf_factura);self.comprobante(tipo_ncf,ncf)
            nota=emitir_nota_venta(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente=f"pdf-com-{indice}"),tipo=tipo,factura_id=f.pk,motivo=f"Motivo comercial {tipo}",modalidad="COMERCIAL",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
            response=self.client.get(reverse("comercial:nota_pdf",args=[tipo.lower(),nota.pk]));texto="\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(response.content)).pages)
            titulo="NOTA DE CR" if tipo=="CREDITO" else "NOTA DE D"
            for esperado in (titulo,nota.numero,ncf,f.numero,f.ncf,"PRODUCTO","PRECIO SIN ITBIS","FIRMA Y SELLO DE LA EMPRESA"):
                self.assertIn(esperado,texto)
            self.assertNotIn("GUBERNAMENTAL",texto);self.assertNotIn("E33/E34",texto)

    def test_pdf_electronico_sin_datos_fiscales_autenticos_permanece_bloqueado(self):
        self.client.force_login(self.user)
        casos=(("CREDITO","E34","E340000000001","E310000000001"),("DEBITO","E33","E330000000001","E310000000002"))
        for indice,(tipo,tipo_ncf,ncf,ncf_factura) in enumerate(casos,1):
            f,d=self.factura(numero=f"FV-ECF-{indice}",ncf=ncf_factura);self.comprobante(tipo_ncf,ncf)
            from comercial.application.note_drafts import guardar_borrador_electronico
            nota=guardar_borrador_electronico(
                context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente=f"pdf-ecf-{indice}"),
                tipo=tipo,factura_id=f.pk,motivo="Referencia electrónica interna",modalidad="COMERCIAL",
                lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
            self.assertEqual((nota.estado,nota.ncf,nota.comprobante_id),("BORRADOR","",None))
            response=self.client.get(reverse("comercial:nota_pdf",args=[tipo.lower(),nota.pk]))
            self.assertEqual(response.status_code,409);self.assertFalse(response.content.startswith(b"%PDF"));self.assertIn("DGII",response.content.decode())
            detalle=self.client.get(reverse("comercial:nota_detalle",args=[tipo.lower(),nota.pk]))
            self.assertContains(detalle,"Borrador interno");self.assertNotContains(detalle,"Descargar PDF")

    def test_borrador_electronico_es_editable_previsualizable_y_no_afecta_cxc(self):
        f,d=self.factura(numero="FV-ECF-DRAFT",ncf="E310000000099");saldo=f.cuenta_cobrar.saldo
        self.client.force_login(self.user)
        crear=reverse("comercial:nota_crear",args=[f.pk])
        response=self.client.post(crear,{"tipo":"credito","modalidad":"COMERCIAL","motivo":"Borrador inicial","token":"draft-1",f"seleccionar_{d.pk}":"on",f"cantidad_{d.pk}":"2"})
        self.assertEqual(response.status_code,302)
        nota=NotaCreditoVenta.objects.get(factura=f)
        self.assertEqual((nota.estado,nota.ncf,nota.comprobante_id),("BORRADOR","",None))
        f.cuenta_cobrar.refresh_from_db();self.assertEqual(f.cuenta_cobrar.saldo,saldo)
        self.assertFalse(MovimientoCxC.objects.filter(cuenta=f.cuenta_cobrar,tipo="NOTA_CREDITO").exists())
        preview=self.client.get(reverse("comercial:nota_pdf_previsualizar",args=["credito",nota.pk]))
        self.assertEqual(preview.status_code,200);self.assertTrue(preview.content.startswith(b"%PDF"))
        texto="\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(preview.content)).pages)
        self.assertIn("BORRADOR",texto);self.assertIn("SIN VALIDEZ FISCAL",texto);self.assertNotIn("C.digo de seguridad",texto)
        editar=reverse("comercial:nota_editar",args=["credito",nota.pk])
        self.client.post(editar,{"modalidad":"GUBERNAMENTAL","motivo":"Borrador corregido",f"seleccionar_{d.pk}":"on",f"cantidad_{d.pk}":"1"})
        nota.refresh_from_db();self.assertEqual((nota.motivo,nota.modalidad,nota.total),("Borrador corregido","GUBERNAMENTAL",Decimal("118.00")))

    def test_pdf_emitido_se_conserva_y_ver_descargar_entregan_mismos_bytes(self):
        f,d=self.factura(numero="FV-PDF-HIST");self.comprobante("B04","B0400000098")
        with tempfile.TemporaryDirectory() as media_root,override_settings(MEDIA_ROOT=media_root):
            nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Histórico",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
            self.assertTrue(nota.pdf_original)
            self.client.force_login(self.user)
            ver=self.client.get(reverse("comercial:nota_pdf",args=["credito",nota.pk]));nota.refresh_from_db()
            self.assertEqual(ver.status_code,200);self.assertTrue(ver["Content-Disposition"].startswith("inline"))
            self.assertTrue(nota.pdf_original);self.assertEqual(nota.pdf_hash,hashlib.sha256(ver.content).hexdigest());self.assertEqual(nota.pdf_plantilla_version,"notas-tradicionales-v1")
            descargar=self.client.get(reverse("comercial:nota_pdf_descargar",args=["credito",nota.pk]))
            self.assertTrue(descargar["Content-Disposition"].startswith("attachment"));self.assertEqual(descargar.content,ver.content)
            nota.pdf_hash="0"*64
            with self.assertRaisesMessage(ValidationError,"inmutable"):nota.save()

    def test_historial_unificado_filtra_y_no_expone_otro_tenant(self):
        f,d=self.factura(numero="FV-FILTRO",ncf="");emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Filtro",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        otra_factura,_=self.factura(empresa=self.other,cliente=self.other_client,moneda=self.ome,ncf="",numero="FV-AJENA")
        NotaCreditoVenta.objects.create(empresa=self.other,numero="NC-AJENA",factura=otra_factura,motivo="Ajena",estado="BORRADOR",creado_por=self.other_user)
        self.client.force_login(self.user);response=self.client.get(reverse("comercial:notas_historial"),{"factura":"FV-FILTRO","tipo":"credito"})
        self.assertContains(response,"FV-FILTRO");self.assertNotContains(response,"FV-AJENA");self.assertNotContains(response,"NC-AJENA")

    def test_nota_emitida_no_se_elimina_fisicamente(self):
        f,d=self.factura(ncf="");nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Conservar",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        with self.assertRaisesMessage(ValidationError,"no se eliminan"):
            nota.delete()

    def test_reversion_fiscal_se_bloquea_hasta_confirmacion(self):
        f,d=self.factura();self.comprobante("B04","B0400000097")
        resultado=emitir_nota_credito_integrada(context=self.ctx,factura_id=f.pk,motivo="Control fiscal",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);nota=NotaCreditoVenta.objects.get(pk=resultado["nota_id"])
        solicitud=solicitar_anulacion_nota(context=self.ctx,tipo="CREDITO",nota_id=nota.pk,motivo="Corrección fiscal")
        autorizar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.approver),solicitud_id=solicitud.pk)
        with self.assertRaisesMessage(ValidationError,"gestión fiscal"):
            ejecutar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.executor),solicitud_id=solicitud.pk)

    def test_usuario_sin_permiso_no_puede_emitir(self):
        f,_=self.factura(ncf="");usuario=User.objects.create_user("sin-notas",password="x");self.client.force_login(usuario)
        self.assertEqual(self.client.get(reverse("comercial:nota_crear",args=[f.pk])+"?tipo=credito").status_code,403)

    def test_numeracion_interna_separada_por_tipo(self):
        f,d=self.factura();self.comprobante("B04","B0400000001");self.comprobante("B03","B0300000001")
        nc=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="NC",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        nd=emitir_nota_venta(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="nd"),tipo="DEBITO",factura_id=f.pk,motivo="ND",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        self.assertTrue(nc.numero.startswith("NC-"));self.assertTrue(nd.numero.startswith("ND-"))

    def test_nota_detallada_se_contabiliza(self):
        f,d=self.factura(ncf="")
        resultado=emitir_nota_credito_integrada(context=self.ctx,factura_id=f.pk,motivo="Integración contable",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        self.assertTrue(resultado["asiento_id"]);self.assertTrue(AsientoContable.objects.filter(pk=resultado["asiento_id"],empresa=self.empresa).exists())

    def test_anulacion_credito_autorizada_revierte_cxc_contabilidad_y_conserva_ncf(self):
        f,d=self.factura();cf=self.comprobante("B04","B0400000001")
        resultado=emitir_nota_credito_integrada(context=self.ctx,factura_id=f.pk,motivo="Crédito reversible",modalidad="GUBERNAMENTAL",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);nota=NotaCreditoVenta.objects.get(pk=resultado["nota_id"])
        solicitud=solicitar_anulacion_nota(context=self.ctx,tipo="CREDITO",nota_id=nota.pk,motivo="Documento emitido por error")
        self.assertEqual(solicitud.estado_fiscal,"PENDIENTE_GESTION_FISCAL")
        autorizada=autorizar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.approver),solicitud_id=solicitud.pk)
        from django.utils import timezone
        from comercial.application.note_cancellation import (
            confirmar_gestion_fiscal_nota, documentar_gestion_fiscal_nota,
        )
        from django.core.exceptions import PermissionDenied

        def gestor(nombre, permiso):
            actor = User.objects.create_user(nombre)
            actor.user_permissions.add(Permission.objects.get(
                content_type__app_label="comercial", codename=permiso,
            ))
            return OperationContext(empresa=self.empresa, usuario=actor)

        documentador = gestor("documentar-sintetico", "documentar_gestion_fiscal_nota")
        confirmador = gestor("confirmar-sintetico", "confirmar_gestion_fiscal_nota")
        with self.assertRaises(ValidationError):
            confirmar_gestion_fiscal_nota(context=confirmador, solicitud_id=solicitud.pk)
        with self.assertRaises(PermissionDenied):
            confirmar_gestion_fiscal_nota(context=documentador, solicitud_id=solicitud.pk)
        documentar_gestion_fiscal_nota(
            context=documentador, solicitud_id=solicitud.pk, referencia="FICTICIO-1",
            resultado="Prueba aislada", procedencia="Fixture local", fecha_gestion=timezone.now(),
        )
        confirmar_gestion_fiscal_nota(context=confirmador, solicitud_id=solicitud.pk)
        ejecutada=ejecutar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.executor),solicitud_id=autorizada.pk)
        nota.refresh_from_db();f.cuenta_cobrar.refresh_from_db();cf.refresh_from_db()
        self.assertEqual((nota.estado,f.cuenta_cobrar.saldo,ejecutada.estado),("ANULADA",Decimal("1180.00"),"EJECUTADA"))
        self.assertEqual(nota.ncf,"B0400000001");self.assertTrue(cf.usado)
        self.assertTrue(ReversionContable.objects.filter(asiento_reversion_id=ejecutada.asiento_reversion_id).exists())
        self.client.force_login(self.user)
        ruta_pdf = reverse("comercial:nota_pdf", args=["credito", nota.pk])
        self.assertEqual(hashlib.sha256(self.client.get(ruta_pdf).content).hexdigest(), nota.pdf_hash)
        self.assertTrue(MovimientoCxC.objects.filter(cuenta=f.cuenta_cobrar,tipo="REVERSO",referencia=f"ANUL:{nota.numero}").exists())
        self.assertTrue(EventoAuditoria.objects.filter(empresa=self.empresa,modulo="o2c_notas",object_id=solicitud.pk).count()>=3)
        repetida=ejecutar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.executor),solicitud_id=solicitud.pk);self.assertEqual(repetida.pk,solicitud.pk);self.assertEqual(MovimientoCxC.objects.filter(referencia=f"ANUL:{nota.numero}").count(),1)

    def test_anulacion_bloquea_solo_fila_principal_con_relaciones_opcionales(self):
        factura, detalle = self.factura(ncf="")
        nota = emitir_nota_venta(
            context=self.ctx,
            tipo="CREDITO",
            factura_id=factura.pk,
            motivo="Ajuste sin comprobante",
            lineas=[{"detalle_id": detalle.pk, "cantidad": "1"}],
        )

        solicitud = solicitar_anulacion_nota(
            context=self.ctx,
            tipo="CREDITO",
            nota_id=nota.pk,
            motivo="Validar bloqueo PostgreSQL",
        )

        self.assertIsNone(nota.comprobante_id)
        self.assertEqual(solicitud.nota_credito_id, nota.pk)
        self.assertEqual(solicitud.estado, "SOLICITADA")

    def test_solicitante_no_puede_autorizar_y_sin_autorizacion_no_ejecuta(self):
        f,d=self.factura(ncf="");nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);solicitud=solicitar_anulacion_nota(context=self.ctx,tipo="CREDITO",nota_id=nota.pk,motivo="Error")
        with self.assertRaisesMessage(ValidationError,"solicitante"):autorizar_anulacion_nota(context=self.ctx,solicitud_id=solicitud.pk)
        with self.assertRaisesMessage(ValidationError,"autorizada"):ejecutar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.executor),solicitud_id=solicitud.pk)

    def test_reversion_debito_con_pago_posterior_que_generaria_saldo_favor_se_bloquea(self):
        f,d=self.factura(ncf="");nota=emitir_nota_venta(context=self.ctx,tipo="DEBITO",factura_id=f.pk,motivo="Cargo",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);solicitud=solicitar_anulacion_nota(context=self.ctx,tipo="DEBITO",nota_id=nota.pk,motivo="Revertir cargo");autorizar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.approver),solicitud_id=solicitud.pk)
        f.cuenta_cobrar.saldo=Decimal("50");f.cuenta_cobrar.save(update_fields=["saldo"])
        with self.assertRaisesMessage(ValidationError,"saldo a favor"):ejecutar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=self.executor),solicitud_id=solicitud.pk)
        nota.refresh_from_db();solicitud.refresh_from_db();self.assertEqual((nota.estado,solicitud.estado),("EMITIDA","AUTORIZADA"))

    def test_solicitud_anulacion_es_idempotente_y_aislada_por_empresa(self):
        f,d=self.factura(ncf="");nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);args=dict(context=self.ctx,tipo="CREDITO",nota_id=nota.pk,motivo="Duplicada")
        a=solicitar_anulacion_nota(**args);b=solicitar_anulacion_nota(**args);self.assertEqual(a.pk,b.pk);self.assertEqual(SolicitudAnulacionNotaVenta.objects.count(),1)
        with self.assertRaises(NotaCreditoVenta.DoesNotExist):solicitar_anulacion_nota(context=OperationContext(empresa=self.other,usuario=self.other_user),tipo="CREDITO",nota_id=nota.pk,motivo="Cruce")

    def test_endpoints_anulacion_rechazan_get(self):
        f,d=self.factura(ncf="");nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}]);self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("comercial:nota_anulacion_solicitar",args=["credito",nota.pk])).status_code,405)

    def test_permisos_anulacion_se_asignan_a_roles_sin_conceder_ejecucion_contable(self):
        call_command("configurar_roles_comerciales",verbosity=0)
        admin=Group.objects.get(name="Administrador Comercial");gerente=Group.objects.get(name="Gerente Comercial");facturacion=Group.objects.get(name="Facturación")
        self.assertTrue(admin.permissions.filter(codename="ejecutar_anulacion_nota").exists())
        self.assertTrue(gerente.permissions.filter(codename="solicitar_anulacion_nota").exists());self.assertTrue(gerente.permissions.filter(codename="autorizar_anulacion_nota").exists());self.assertFalse(gerente.permissions.filter(codename="ejecutar_anulacion_nota").exists())
        self.assertTrue(facturacion.permissions.filter(codename="solicitar_anulacion_nota").exists())
        self.assertFalse(admin.permissions.filter(codename="contabilizar_asiento").exists())

    def test_usuario_sin_permiso_no_puede_solicitar_anulacion(self):
        f,d=self.factura(ncf="");nota=emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="Ajuste",lineas=[{"detalle_id":d.pk,"cantidad":"1"}])
        with self.assertRaises(PermissionDenied):solicitar_anulacion_nota(context=OperationContext(empresa=self.empresa,usuario=User.objects.create_user("sin-anular")),tipo="CREDITO",nota_id=nota.pk,motivo="No autorizado")

    def test_original_privado_tamper_huerfano_y_tenant(self):
        from unittest.mock import patch

        factura, linea = self.factura(numero="FV-PRIVADA")
        self.comprobante("B04", "B0400000883")
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            with self.assertRaisesMessage(ValidationError, "conservar el original"), patch(
                "django.core.files.storage.FileSystemStorage._save", side_effect=OSError("disco no disponible"),
            ):
                emitir_nota_venta(context=self.ctx, tipo="CREDITO", factura_id=factura.pk, motivo="Ajuste",
                                  lineas=[{"detalle_id": linea.pk, "cantidad": "1"}])
            factura.cuenta_cobrar.refresh_from_db()
            self.assertEqual(factura.cuenta_cobrar.saldo, Decimal("1180"))
            self.assertFalse(NotaCreditoVenta.objects.filter(factura=factura).exists())
            nota = emitir_nota_venta(context=self.ctx, tipo="CREDITO", factura_id=factura.pk, motivo="Ajuste",
                                      lineas=[{"detalle_id": linea.pk, "cantidad": "1"}])
            vista = reverse("comercial:nota_pdf", args=["credito", nota.pk])
            self.client.force_login(self.other_user)
            self.assertEqual(self.client.get(vista).status_code, 404)
            self.client.force_login(self.user)
            with patch("comercial.note_views._render_pdf", side_effect=AssertionError("No regenerar")):
                self.assertEqual(self.client.get(vista).status_code, 200)
                self.assertIn(self.client.get(nota.pdf_original.url).status_code, (403, 404))
                from pathlib import Path
                ruta = Path(nota.pdf_original.path)
                self.assertTrue(ruta.resolve().is_relative_to(Path(media).resolve()))
                ruta.write_bytes(b"%PDF-alterado")
                self.assertEqual(self.client.get(vista).status_code, 409)
                ruta.rename(ruta.with_suffix(".inaccesible"))
                self.assertEqual(self.client.get(vista).status_code, 409)
                self.assertFalse(ruta.exists())

    def test_documento_previo_sin_original_falla_sin_reconstruir(self):
        from unittest.mock import patch

        factura, _ = self.factura(numero="LEG-FV")
        antigua = NotaCreditoVenta.objects.create(
            numero="LEG-NC", empresa=self.empresa, factura=factura, motivo="Control",
            ncf="B0400000311", total=Decimal("1"), creado_por=self.user, estado="EMITIDA",
        )
        self.client.force_login(self.user)
        with patch("comercial.note_views._render_pdf", side_effect=AssertionError("No regenerar")):
            for vista in ("comercial:nota_pdf", "comercial:nota_pdf_descargar"):
                resp = self.client.get(reverse(vista, args=["credito", antigua.pk]))
                self.assertEqual(resp.status_code, 409)
                self.assertNotIn(b"%PDF", resp.content)
        antigua.refresh_from_db()
        self.assertFalse(antigua.pdf_original)
        self.assertFalse(antigua.pdf_hash)

    def test_soportes_financieros_no_entran_por_el_servidor_estatico(self):
        import runpy
        from django.conf import settings
        from django.urls.resolvers import URLResolver, RegexPattern
        from panaderia_saas.media_views import protected_media

        # Reconstruir la tabla bajo ambas configuraciones; cambiar DEBUG solo
        # en el cliente no volvería a evaluar urlpatterns.
        for debug in (True, False):
            with self.subTest(debug=debug), override_settings(DEBUG=debug):
                rutas = runpy.run_module(settings.ROOT_URLCONF)["urlpatterns"]
                for recurso in (
                    "comercial/notas/1/credito/NC-X.pdf",
                    "comercial/notas/anulaciones/1/soporte.pdf",
                    "nomina/pagos/soportes/pago.pdf", "nomina/recibos/volante.pdf",
                    "nomina/regalia/acumulados/ajuste.pdf", "nomina/descuentos/autorizacion.pdf",
                    "nomina/prestamos/acuerdo.pdf", "rrhh/documentos/respaldo.pdf",
                ):
                    coincidencia = URLResolver(RegexPattern(r"^/"), tuple(rutas)).resolve("/media/" + recurso)
                    self.assertIs(coincidencia.func, protected_media, recurso)
