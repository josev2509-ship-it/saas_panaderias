from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from contabilidad.models import (CuentaPorPagarEnterprise, FacturaProveedor, MovimientoCxP, OrdenPago,
                                 SolicitudPago, AplicacionPago, AsientoContable)
from contabilidad.cxp_services import registrar_factura
from conduces.models import Empresa
from core.models import RegistroIdempotencia
from tesoreria.models import CuentaBancariaEmpresa, MovimientoTesoreria

from . import tests_p2p_operational as fixtures
from .models import Proveedor


def factura(ctx, supplier, currency, number="CP-100", amount="10000"):
    today = timezone.localdate()
    doc = FacturaProveedor.objects.create(
        empresa=ctx.empresa, proveedor=supplier, numero=number, ncf="B0100000341", estado="VALIDADA",
        total=Decimal(amount), subtotal=Decimal(amount), creado_por=ctx.usuario, fecha=today,
        vence_el=today+timedelta(days=21), moneda=currency,
    )
    return registrar_factura(context=ctx, factura=doc)


def url_list(area):
    return reverse("compras:p2p_recurso_lista", args=[area])


def url_document(area, x):
    return reverse("compras:p2p_recurso_detalle", args=[area, x.pk])


def detail(account):
    return reverse("core:enterprise_cxp_detail", args=[account.pk])


def pay(account):
    return reverse("core:enterprise_payment_create", args=[account.pk])


def amounts(account, bank, amount, **extra):
    return dict(cuenta=account.pk, cuenta_bancaria=bank.pk, monto=amount, operacion=str(uuid4()),
                referencia="REF-CI", metodo="TRANSFERENCIA") | extra


def escenario(case):
    fixtures.P2PTransactionalE2E.setUp(case)
    case.client.force_login(case.user)
    case.account = factura(case.ctx, case.proveedor, case.moneda)
    case.bank = CuentaBancariaEmpresa.objects.create(
        empresa=case.empresa, banco="Banco sintético", numero_enmascarado="***0811", moneda=case.moneda,
        saldo=Decimal("80000"), activa=True,
    )


def huella():
    return [list(model.objects.order_by("pk").values()) for model in (
        Proveedor, CuentaPorPagarEnterprise, MovimientoCxP, FacturaProveedor, SolicitudPago, OrdenPago,
        AplicacionPago, MovimientoTesoreria, AsientoContable, RegistroIdempotencia,
    )]


class CarteraTest(TestCase):
    def setUp(self):
        escenario(self)
        self.lista = reverse("core:enterprise_cxp")
        self.documento = url_document("facturas", self.account.factura)
        self.ficha = reverse("compras:detalle", args=[self.proveedor.pk])

    def test_paginas_reales_y_consultas_no_escriben(self):
        before = huella()
        cases = [
            (reverse("compras:dashboard"), "Compras"), (reverse("compras:p2p_dashboard"), "Compras"),
            (reverse("compras:lista"), "Proveedor P2P"), (reverse("compras:crear"), "Consultar"),
            (reverse("compras:editar", args=[self.proveedor.pk]), self.proveedor.razon_social),
            (self.ficha, "CP-100"), (url_list("proveedores"), self.proveedor.razon_social),
            (url_list("facturas"), "CP-100"), (self.documento, "B0100000341"),
            (url_list("cxp"), "CP-100"), (url_document("cxp", self.account), "CP-100"),
            (self.lista, "CP-100"), (detail(self.account), "CP-100"),
            (pay(self.account), 'name="monto"'), (url_list("pagos"), "Pagos"),
            (reverse("core:enterprise_payment_create_general"), 'name="cuenta_bancaria"'),
            (reverse("compras:p2p_wizard", args=["factura"]), "recepción"),
            (reverse("compras:p2p_wizard", args=["pago"]), "orden"),
        ]
        for url, body in cases:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), body)
        self.assertEqual(huella(), before)

    def test_parcial_total_reintento_reversion_y_presentacion(self):
        account = self.account
        request = amounts(account, self.bank, "4000.00")
        for _ in range(2):
            response = self.client.post(pay(account), request)
            self.assertEqual(response.status_code, 302, response.content[:120])
        order = OrdenPago.objects.get()
        self.assertContains(self.client.get(response.url), order.numero)
        for url in (detail(account), self.documento, self.lista, self.ficha, url_list("cxp")):
            with self.subTest(url=url):
                response = self.client.get(url)
                clean = response.content.decode().replace(",", "").replace(".", "").replace("\xa0", "").replace(" ", "")
                for v in ("1000000", "400000", "600000"):
                    self.assertIn(v, clean, (url, v))
        request2 = amounts(account, self.bank, "6000.00", referencia="REF-02")
        for _ in range(2):
            response = self.client.post(pay(account), request2)
            self.assertEqual(response.status_code, 302, response.content[:120])
        self.assertEqual(OrdenPago.objects.count(), 2)
        self.assertEqual(MovimientoTesoreria.objects.count(), 2)
        self.assertContains(self.client.get(self.lista, {"pago":"saldada"}), "CP-100")
        self.assertNotContains(self.client.get(self.lista, {"pago":"pendiente"}), "CP-100")
        for _ in range(2):
            response = self.client.post(reverse("compras:p2p_accion", args=["pago",order.pk,"revertir"]),
                                        {"motivo":"Corrección documentada de la aplicación inicial"})
            self.assertEqual(response.status_code, 302)
        row = self.client.get(detail(account)).context["resumen"]
        self.assertEqual((row["original"], row["pagos"], row["reversos"], row["saldo"]),
                         (10000, 10000, 4000, 4000))
        self.assertFalse(row["alertas"])
        self.assertEqual(MovimientoTesoreria.objects.count(), 3)
        self.assertEqual(self.client.get(url_list("pagos")).context["pagina"].paginator.count, 2)

    def test_incidente_no_repara_y_nota_no_se_suma_al_acumulado(self):
        bill = self.account
        def adjust(tipo, valor):
            prev = bill.saldo
            bill.saldo += Decimal(valor)
            MovimientoCxP.objects.create(cuenta=bill, saldo_anterior=prev, saldo_posterior=bill.saldo,
                                         monto=Decimal(valor), tipo=tipo)
        adjust("NOTA_DEBITO", "25")
        adjust("NOTA_CREDITO", "-100")
        adjust("COMPENSACION", "-400")
        adjust("REVERSO_COMPENSACION", "400")
        bill.monto_original += Decimal("25")
        bill.save()
        result = self.client.get(detail(bill)).context["resumen"]
        self.assertEqual((result["saldo"],result["ajustes"],result["pagos"],result["compensaciones"],
                          result["reversos"],result["alertas"]), (9925,-75,0,400,400,[]))
        bill.saldo += 1
        bill.save()
        before = huella()
        for url in [self.ficha, self.lista, detail(bill)]:
            self.assertTrue(self.client.get(url).content)
        self.assertTrue(self.client.get(detail(bill)).context["resumen"]["alertas"])
        self.assertEqual(huella(), before)

    def test_acceso_minimo_y_sin_empresa(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.lista).status_code, 302)
        self.user.user_permissions.clear()
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label="compras",codename="view_proveedor"))
        self.client.force_login(self.user)
        for url in [self.lista, self.documento, pay(self.account), detail(self.account), url_list("pagos"),
                    url_list("cxp"), url_list("facturas"), reverse("core:enterprise_cxp_export",args=["xlsx"])]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code,403)
        self.assertNotContains(self.client.get(self.ficha), "CP-100")
        self.assertNotContains(self.client.get(reverse("compras:lista")), "Saldo actual")
        self.assertNotContains(self.client.get(reverse("compras:dashboard")),"CP-100")

    def test_filtros_paginacion_excel_vencimiento_y_monedas(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from catalogos.models import Moneda, MonedaEmpresa
        from .models import Proveedor
        supplier = Proveedor.objects.create(empresa=self.empresa, codigo="X800", razon_social="Suministros adicionales",
                                             tipo_persona="JURIDICA", creado_por=self.user)
        other = MonedaEmpresa.objects.create(
            empresa=self.empresa, moneda=Moneda.objects.create(codigo="EUR", nombre="Euro", simbolo="€"),
        )
        today = timezone.localdate()
        for i in range(27):
            amount = "3.50" if i == 0 else "120"
            obj = FacturaProveedor.objects.create(
                empresa=self.empresa, proveedor=supplier, numero=f"UNICA-{i:02}", fecha=today,
                vence_el=today, moneda=other if not i else self.moneda, subtotal=amount, total=amount,
                estado="VALIDADA", creado_por=self.user,
            )
            CuentaPorPagarEnterprise.objects.create(
                empresa=self.empresa, factura=obj, proveedor=supplier, moneda=obj.moneda,
                monto_original=amount, saldo=amount, vence_el=today, creado_por=self.user,
            )
        before = huella()
        filters = dict(q="UNICA-", pago="pendiente", proveedor=supplier.pk, orden="documento",
                       empresa="987", next="https://externo.invalid", desde=today.isoformat(), hasta=today.isoformat())
        first = self.client.get(self.lista, filters)
        self.assertEqual(len(first.context["pagina"]),25)
        self.assertEqual(first.context["pagina"].paginator.count,27)
        self.assertEqual([(x["moneda__moneda__codigo"],x["importe"]) for x in first.context["totales"]],
                         [("DOP",3120),("EUR",Decimal("3.50"))])
        self.assertNotContains(first,"externo.invalid")
        self.assertContains(first,"page=2")
        second = self.client.get(self.lista, dict(filters, page=2))
        self.assertNotContains(second,"UNICA-00")
        self.assertContains(second,"UNICA-26")
        row = second.context["pagina"][0]
        link = self.client.get(detail(row), dict(filters, page=2)).context["volver"]
        self.assertIn("page=2",link)
        self.assertNotIn("empresa=",link)
        self.assertContains(self.client.get(link),"UNICA-26")
        for url in (url_list("facturas"),self.lista):
            self.assertEqual(self.client.get(url, dict(filters, moneda=other.pk)).context["pagina"].paginator.count,1)
            self.assertFalse(self.client.get(url,{"proveedor":"no-valido"}).context["pagina"])
            self.assertFalse(self.client.get(url,dict(filters, vence="vencida")).context["pagina"])
            self.assertFalse(self.client.get(url,{"desde":"2026-02-31"}).context["pagina"])
        output = self.client.get(reverse("core:enterprise_cxp_export",args=["xlsx"]), dict(filters, moneda=other.pk))
        book=load_workbook(BytesIO(output.content), read_only=True)
        rows=list(book.active.values)
        self.assertEqual(len(rows),2)
        self.assertEqual((rows[1][1],rows[1][3],rows[1][4],rows[1][10]), ("UNICA-00","EUR",3.5,3.5))
        book.close()
        pdf=self.client.get(reverse("core:enterprise_cxp_export",args=["pdf"]), filters)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertEqual(huella(),before)

    def test_empresa_forzada_no_muestra_ni_muta_relaciones(self):
        from catalogos.models import MonedaEmpresa
        actor=User.objects.create_user("otra-identidad")
        other=Empresa.objects.create(usuario=actor, nombre="Segundo centro contable", modulo_compras=True)
        remote=Proveedor.objects.create(empresa=other, creado_por=actor, codigo=self.proveedor.codigo,
                                         razon_social="Otra empresa invisible", tipo_persona="JURIDICA")
        currency=MonedaEmpresa.objects.create(empresa=other, moneda=self.moneda.moneda,activa=True,es_base=True)
        doc=FacturaProveedor.objects.create(empresa=other, proveedor=remote, creado_por=actor,
            fecha=timezone.localdate(), vence_el=timezone.localdate(), numero="NO-MOSTRAR",
            subtotal=Decimal("9999"), total=Decimal("9999"), moneda=currency, estado="VALIDADA")
        foreign=CuentaPorPagarEnterprise.objects.create(empresa=other, factura=doc, proveedor=remote, moneda=currency,
            monto_original=doc.total,saldo=doc.total,vence_el=doc.vence_el,creado_por=actor)
        bank=CuentaBancariaEmpresa.objects.create(empresa=other,banco="No mostrar",numero_enmascarado="*9921",
                                                 moneda=currency,saldo=Decimal("50000"),activa=True)
        before=huella()
        for url in [self.lista, url_list("facturas"), url_list("cxp"), self.ficha, reverse("compras:lista")]:
            response=self.client.get(url,{"empresa":other.pk,"tenant":other.pk})
            self.assertNotContains(response, remote.razon_social)
            self.assertNotContains(response, "NO-MOSTRAR")
        for url in [detail(foreign),pay(foreign),url_document("cxp",foreign),url_document("facturas",foreign.factura),
                    reverse("compras:detalle",args=[remote.pk])]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(self.client.post(pay(self.account), amounts(foreign,self.bank,"50")).status_code,404)
        self.assertEqual(self.client.post(pay(self.account), amounts(self.account,bank,"50")).status_code,400)
        self.assertEqual(self.client.post(reverse("compras:p2p_accion",args=["factura",foreign.factura_id,"validar"])).status_code,404)
        self.assertEqual(huella(),before)
        self.account.proveedor = remote
        self.account.save(update_fields=["proveedor"])
        self.assertEqual(self.client.get(detail(self.account)).status_code,404)
        self.assertNotContains(self.client.get(self.lista),remote.razon_social)

    def test_saldo_referencia_periodo_y_conciliacion(self):
        account = self.account
        before=huella()
        for change in ({"monto":"0"}, {"monto":"10000.01"}, {"monto":"100.999"}, {"metodo":"COMPENSACION"},
                       {"monto":"NaN"},{"operacion":"no-es-operacion"}):
            response=self.client.post(pay(account), amounts(account,self.bank,"100") | change)
            self.assertEqual(response.status_code,400)
            self.assertContains(response,"errorlist",status_code=400)
        self.assertEqual(before, huella())
        self.periodo.estado="CERRADO"
        self.periodo.save(update_fields=["estado"])
        self.assertEqual(self.client.post(pay(account), amounts(account,self.bank,"100")).status_code,400)
        self.assertEqual(before,huella())
        self.periodo.estado="ABIERTO"
        self.periodo.save(update_fields=["estado"])
        data=amounts(account,self.bank,"500")
        self.assertEqual(self.client.post(pay(account),data).status_code,302)
        order=OrdenPago.objects.get()
        MovimientoTesoreria.objects.filter(pk=order.movimiento_tesoreria_id).update(conciliado=True)
        state=huella()
        self.assertFalse(self.client.get(url_document("pagos",order)).context["reversible"])
        self.assertEqual(self.client.post(pay(account),dict(data,monto="450")).status_code,400)
        endpoint=reverse("compras:p2p_accion",args=["pago",order.pk,"revertir"])
        self.assertEqual(self.client.get(endpoint).status_code,405)
        self.assertEqual(self.client.post(endpoint,{"motivo":"No debe duplicarse"}).status_code,302)
        self.assertEqual(state,huella())

    def test_consulta_identidad_manual_y_sin_efectos(self):
        url=reverse("compras:consultar_identificacion")
        before=huella()
        with override_settings(CONTACT_IDENTITY_CATALOG={"101000001":{"razon_social":"Empresa sugerida"}}):
            response=self.client.post(url,{"identificacion":"101-00000-1","tipo":"RNC"},content_type="application/json")
            self.assertEqual(response.status_code,200,response.content[:138])
            self.assertEqual(response.json()["empresa_id"],self.empresa.pk)
            self.assertNotIn("DGII",str(response.json()))
        self.assertEqual(self.client.get(url).status_code,405)
        self.assertEqual(before,huella())
        response=self.client.post(reverse("compras:crear"),{"razon_social":"Empresa creada manualmente",
            "tipo_persona":"JURIDICA","tipo_identificacion":"RNC","rnc_identificacion":"101-12345-8",
            "nivel_riesgo":"BAJO","limite_credito":"0","plazo_pago_dias":"30","porcentaje_retencion":"0",
            "pais":"República Dominicana","dias_credito":"30","limite_operativo":"0","descuento_habitual":"0",
            "pedido_minimo":"0","plazo_entrega_estimado_dias":"0","retencion_porcentaje_referencia":"0"})
        self.assertEqual(response.status_code,302, list(response.context["form"].errors) if response.context else "")
        self.assertEqual(Proveedor.objects.get(razon_social="Empresa creada manualmente").rnc_normalizado,"101123458")

    def test_ambiguedad_pk_y_redirecciones(self):
        self.assertEqual(self.client.get(reverse("contabilidad:registrar_pago_cxp",args=[self.account.pk])).status_code,409)
        self.assertEqual(self.client.post(reverse("contabilidad:crear_cuenta_por_pagar")).status_code,409)
        for name in ("cuentas_por_pagar","reporte_cuentas_por_pagar"):
            result=self.client.get(reverse("contabilidad:"+name),{"estado":"PENDIENTE","empresa":54,"redirect":"//otro.invalid"})
            self.assertEqual(result.status_code,302)
            self.assertEqual(result.url,self.lista+"?estado=PENDIENTE")
        self.user.user_permissions.clear()
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse("contabilidad:registrar_pago_cxp",args=[self.account.pk])).status_code,403)

    def test_orden_recepcion_y_lineas_no_duplican_factura(self):
        from .p2p_models import OrdenCompraEnterprise, DetalleOrdenCompraEnterprise, RecepcionCompra
        d=timezone.localdate()
        order=OrdenCompraEnterprise.objects.create(
            empresa=self.empresa,numero="OC-080",proveedor=self.proveedor,moneda=self.moneda,creado_por=self.user,
            fecha=d,entrega_desde=d,entrega_hasta=d,estado="RECIBIDA",total=Decimal("200"),
        )
        receipt=RecepcionCompra.objects.create(
            empresa=self.empresa,numero="RX-080",orden=order,fecha=d,almacen=self.almacen,estado="COMPLETA",creado_por=self.user,
        )
        line=DetalleOrdenCompraEnterprise.objects.create(
            orden=order,descripcion="Harina de prueba",cantidad=2,cantidad_recibida=2,precio_unitario=100,total=200,
        )
        url=reverse("compras:p2p_wizard",args=["factura"])
        response=self.client.get(url,{"orden":order.pk})
        self.assertContains(response,"Harina de prueba")
        self.assertNotContains(response,"JSON")
        payload=dict(orden=order.pk,recepcion=receipt.pk,numero="SYN-820",fecha=d,vence_el=d,tasa_cambio=1,
                     descuentos="0",impuesto="20",retenciones="0",cargos="0",anticipos_aplicados=0)
        payload.update({"items-TOTAL_FORMS":1,"items-INITIAL_FORMS":1,"items-0-detalle_orden_id":line.pk,
                        "items-0-cantidad":2,"items-0-precio":"100.00"})
        other=dict(payload,**{"items-0-detalle_orden_id":line.pk+12345})
        self.assertEqual(self.client.post(url,other).status_code,200)
        self.assertEqual(FacturaProveedor.objects.filter(numero="SYN-820").count(),0)
        result=self.client.post(url,payload)
        self.assertEqual(result.status_code,302, result.context["form"].errors if result.context else "")
        invoice=FacturaProveedor.objects.get(numero="SYN-820")
        self.assertContains(self.client.get(result.url),"Harina de prueba")
        self.assertFalse(CuentaPorPagarEnterprise.objects.filter(factura=invoice).exists())
        action=reverse("compras:p2p_accion",args=["factura",invoice.pk,"validar"])
        self.assertEqual(self.client.get(action).status_code,405)
        self.assertEqual(self.client.post(action).status_code,302)
        self.assertEqual(self.client.post(action).status_code,302)
        self.assertEqual(CuentaPorPagarEnterprise.objects.get(factura=invoice).saldo, Decimal("220.00"))
        self.assertFalse(OrdenPago.objects.exists())
        self.assertFalse(MovimientoTesoreria.objects.exists())

    def test_nota_cargo_y_aplicaciones_sin_suma_cruzada(self):
        from .application.financial import crear_nota_credito, crear_nota_debito
        from .application.settlements import proponer_compensacion, aprobar_compensacion, aplicar_compensacion_aprobada
        from . import cartera
        account = self.account
        crear_nota_credito(context=self.ctx, factura_id=account.factura_id, numero="NC-A", monto=100, motivo="Ajuste de valor")
        crear_nota_debito(context=self.ctx, factura_id=account.factura_id, numero="ND-A", monto=25, motivo="Flete del proveedor")
        account.refresh_from_db()
        self.assertEqual(account.saldo,Decimal("9925"))
        detail_context=self.client.get(detail(account)).context
        self.assertEqual(detail_context["resumen"]["ajustes"],-75)
        self.assertEqual(detail_context["resumen"]["original"],10000)
        self.assertFalse(detail_context["resumen"]["alertas"])
        self.assertEqual(detail_context["resumen"]["pagos"],0)
        self.assertEqual(self.client.get(self.lista).context["pagina"][0].resumen,detail_context["resumen"])

    def test_formulario_de_pago_y_lectura_sin_post_transversal(self):
        approver = User.objects.create_user("consulta-sintetica")
        comp=Empresa.objects.create(usuario=approver,nombre="Finanzas aparte",modulo_compras=True)
        approver.user_permissions.add(Permission.objects.get(content_type__app_label="contabilidad",
                                                              codename="view_cuentaporpagarenterprise"))
        self.client.force_login(approver)
        for url in (self.lista, url_list("cxp"),reverse("core:enterprise_cxp_export",args=["xlsx"])):
            response=self.client.get(url, {"empresa_id":self.empresa.pk,"q":"CP-100"})
            self.assertEqual(response.status_code,200)
            self.assertNotIn(b"Proveedor P2P",response.content)
        self.assertEqual(self.client.get(detail(self.account)).status_code,404)
        self.assertEqual(self.client.post(pay(self.account),amounts(self.account,self.bank,"70")).status_code,403)
        self.assertEqual(self.client.get(reverse("compras:p2p_wizard",args=["factura"])).status_code,403)
        self.assertEqual(self.client.post(reverse("compras:consultar_identificacion"), {}).status_code,403)
        self.assertFalse(MovimientoTesoreria.objects.exists())

    def test_movimiento_conciliado_idempotencia_filtros_y_id_forzado(self):
        row=self.account
        self.assertTrue(self.client.get(self.documento).context["cuenta"])
        data=amounts(row,self.bank,"110", referencia="APLICA-1")
        result=self.client.post(pay(row),data)
        self.assertEqual(result.status_code,302)
        order=OrdenPago.objects.get()
        self.assertEqual(result.url,url_document("pagos",order))
        self.assertContains(self.client.get(result.url), "APLICA-1")
        self.assertContains(self.client.get(url_list("pagos"),{"q":"CP-100"}), "APLICA-1")
        self.assertContains(self.client.get(url_list("facturas"),{"pago":"pendiente"}), "CP-100")
        self.assertNotContains(self.client.get(url_list("facturas"),{"pago":"saldada"}), "CP-100")
        bad=self.client.post(pay(row),dict(data,cuenta="no-es-un-pk"))
        self.assertEqual(bad.status_code,404)
        self.assertEqual(OrdenPago.objects.count(),1)

    def test_heredada_no_crea_por_get_y_cuenta_bloqueada(self):
        account=self.account
        account.bloqueada=True
        account.save(update_fields=["bloqueada"])
        state=huella()
        self.assertRedirects(self.client.get(pay(account)),detail(account))
        res=self.client.post(pay(account),amounts(account,self.bank,"200"))
        self.assertEqual(res.status_code,400)
        self.assertTrue(res.context["form"].errors)
        self.assertNotContains(self.client.get(detail(account)),pay(account))
        self.assertEqual(huella(),state)

    def test_permisos_de_exportacion_y_lote_atomico(self):
        b=factura(self.ctx,self.proveedor,self.moneda,"CP-345","200")
        url=reverse("core:enterprise_payment_multiple")
        page=self.client.get(url)
        self.assertContains(page,'name="operacion"')
        post=dict(operacion=str(uuid4()),monto_total="320.00",cuenta_bancaria=self.bank.pk,referencia="LOTE-812",
                  cuentas=[self.account.pk,b.pk])
        post.update({f"monto_{self.account.pk}":"100",f"monto_{b.pk}":"220"})
        before=huella()
        self.client.post(url,post)
        self.assertEqual(huella(),before)
        post[f"monto_{b.pk}"]="200"
        for _ in range(2):
            self.assertEqual(self.client.post(url,post).status_code,302)
        self.assertEqual(MovimientoTesoreria.objects.count(),2)
        self.assertEqual(OrdenPago.objects.count(),2)
        b.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual((b.saldo,self.account.saldo),(0,9900))

    def test_cesion_entre_propuesta_y_aplicacion_no_afecta_saldos(self):
        from django.core.exceptions import ValidationError
        from comercial.models import Cliente, FacturaVenta, CuentaPorCobrar, CesionFactoring
        from .application.settlements import (
            proponer_compensacion, aprobar_compensacion, aplicar_compensacion_aprobada,
        )

        hoy = timezone.localdate()
        datos = dict(empresa=self.empresa, creado_por=self.user)
        cliente = Cliente.objects.create(**datos, codigo="C-08", tipo_cliente="CLIENTE_PRIVADO",
                                         nombre_comercial="Cliente de prueba")
        origen = FacturaVenta.objects.create(**datos, cliente=cliente, moneda=self.moneda, fecha=hoy,
                                             vence_el=hoy, estado="EMITIDA", total=900, numero="FV-08")
        cxc = CuentaPorCobrar.objects.create(**datos, cliente=cliente, factura=origen, moneda=self.moneda,
                                            fecha_emision=hoy, fecha_vencimiento=hoy, monto_original=900, saldo=900)
        valores = dict(context=self.ctx, cuenta_pagar_id=self.account.pk, cuenta_cobrar_id=cxc.pk, monto=75)
        comp = proponer_compensacion(**valores, clave_idempotencia="antes")
        aprobar_compensacion(context=self.ctx, compensacion_id=comp.pk)
        CesionFactoring.objects.create(**datos, cuenta=cxc, numero="CF-08", factor="Tercero",
                                        porcentaje_anticipo=80, monto_cedido=900, estado="CEDIDA")
        antes = huella()
        with self.assertRaisesMessage(ValidationError, "factor"):
            aplicar_compensacion_aprobada(context=self.ctx, compensacion_id=comp.pk)
        with self.assertRaisesMessage(ValidationError, "factor"):
            proponer_compensacion(**valores, clave_idempotencia="despues")
        comp.refresh_from_db()
        cxc.refresh_from_db()
        self.assertEqual(comp.estado, "APROBADA")
        self.assertEqual(cxc.saldo, 900)
        self.assertEqual(huella(), antes)

    def test_tablero_filtra_cartera_y_asistente_no_escribe_al_consultar(self):
        url = reverse("core:enterprise_finance")
        self.assertContains(self.client.get(url), self.lista)
        inicio = reverse("compras:p2p_wizard_enterprise_iniciar", args=["compra"])
        self.assertEqual(self.client.get(inicio).status_code, 405)
        lector = User.objects.create_user("consulta-sin-cxp")
        Empresa.objects.create(usuario=lector, nombre="Consulta 08", modulo_compras=True)
        self.client.force_login(lector)
        self.assertNotContains(self.client.get(url), self.lista)

    def test_pr2_04_anulacion_exige_revertir_compensacion_historica(self):
        from django.core.exceptions import ValidationError
        from comercial.application.legacy_cxc import (
            cancelar_cxc_factura_historica, crear_cxc_factura_historica,
        )
        from comercial.models import Cliente, MovimientoCxC
        from conduces.models import ComprobanteFiscal, Factura
        from .application.settlements import aplicar_compensacion, revertir_compensacion

        Cliente.objects.create(
            empresa=self.empresa, codigo="CLI-H", tipo_cliente=Cliente.Tipo.INSTITUCION_GUBERNAMENTAL,
            nombre_comercial="Institución", rnc_cedula="401-50561-4", condicion_pago=Cliente.CondicionPago.CREDITO,
            dias_credito=30, moneda_comercial=self.moneda, creado_por=self.user,
        )
        hoy = timezone.localdate()
        comprobante = ComprobanteFiscal.objects.create(
            empresa=self.empresa, tipo="B15", ncf="B1500000001",
            fecha_validez=hoy + timedelta(days=30), usado=True,
        )
        origen = Factura.objects.create(
            empresa=self.empresa, comprobante=comprobante, cliente_nombre="Institución",
            cliente_rnc="401-50561-4", fecha_factura=hoy, fecha_inicio=hoy, fecha_fin=hoy,
            total=1000, estado="emitida",
        )
        c, _ = crear_cxc_factura_historica(factura_id=origen.pk, usuario=self.user)
        a = self.account
        ajuste = aplicar_compensacion(
            context=self.ctx, cuenta_cobrar_id=c.pk, cuenta_pagar_id=a.pk,
            monto=100, clave_idempotencia="historica-con-cxp",
        )
        cancelar = dict(factura_id=origen.pk, usuario=self.user)

        def estado():
            c.refresh_from_db()
            a.refresh_from_db()
            ajuste.refresh_from_db()
            return (
                c.saldo, c.estado, a.saldo, ajuste.estado, huella(),
                list(MovimientoCxC.objects.filter(cuenta=c).order_by("pk").values()),
            )

        previa = estado()
        self.assertEqual((previa[0], previa[2]), (900, 9900))
        with self.assertRaisesMessage(ValidationError, "compensa"):
            cancelar_cxc_factura_historica(**cancelar)
        self.assertEqual(estado(), previa)
        revertir_compensacion(context=self.ctx, compensacion_id=ajuste.pk, motivo="Reverso autorizado")
        a.refresh_from_db()
        self.assertEqual((estado()[0], a.saldo), (1000, 10000))
        cancelar_cxc_factura_historica(**cancelar)
        final = estado()
        self.assertEqual(final[:3], (0, "CANCELADA", 10000))
        cancelar_cxc_factura_historica(**cancelar)
        self.assertEqual(estado(), final)

    def test_dos_compensaciones_reales_no_se_restan_dos_veces_y_propuesta_no_paga(self):
        from comercial.models import Cliente, FacturaVenta, CuentaPorCobrar
        from .application.settlements import aplicar_compensacion, proponer_compensacion, revertir_compensacion

        hoy = timezone.localdate()
        datos = dict(empresa=self.empresa, creado_por=self.user)
        cliente = Cliente.objects.create(**datos, codigo="C-07", tipo_cliente="CLIENTE_PRIVADO",
                                         nombre_comercial="Empresa ficticia")
        origen = FacturaVenta.objects.create(**datos, cliente=cliente, moneda=self.moneda, fecha=hoy,
                                             vence_el=hoy, estado="EMITIDA", total=20000, numero="FV-07")
        cxc = CuentaPorCobrar.objects.create(**datos, cliente=cliente, factura=origen, moneda=self.moneda,
                                            fecha_emision=hoy, fecha_vencimiento=hoy, monto_original=20000, saldo=20000)
        a, b = self.account, factura(self.ctx, self.proveedor, self.moneda, "CP-B", "8000")
        datos = dict(context=self.ctx, cuenta_cobrar_id=cxc.pk)
        x = aplicar_compensacion(**datos, cuenta_pagar_id=a.pk, monto=7000, clave_idempotencia="lote-a")
        aplicar_compensacion(**datos, cuenta_pagar_id=b.pk, monto=5000, clave_idempotencia="lote-b")
        proponer_compensacion(**datos, cuenta_pagar_id=a.pk, monto=125, clave_idempotencia="sin-aplicar")
        antes = huella()
        listado = self.client.get(self.lista).context
        self.assertEqual(listado["totales"][0]["importe"], 6000)
        for cuenta, monto in ((a, 7000), (b, 5000)):
            detalle = self.client.get(detail(cuenta)).context["resumen"]
            self.assertEqual(detalle, next(c.resumen for c in listado["pagina"] if c.pk == cuenta.pk))
            self.assertEqual((detalle["saldo"], detalle["pagos"], detalle["compensaciones"], detalle["alertas"]),
                             (3000, 0, monto, []))
        self.assertEqual(antes, huella())
        revertir_compensacion(context=self.ctx, compensacion_id=x.pk, motivo="Reversión sintética")
        resumen = self.client.get(detail(a)).context["resumen"]
        self.assertEqual((resumen["saldo"], resumen["reversos"], resumen["alertas"]), (10000, 7000, []))
        self.assertEqual(self.client.get(detail(b)).context["resumen"]["saldo"], 3000)

    @override_settings(STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_soportes_no_se_publican_por_conocer_la_url(self):
        from django.contrib.contenttypes.models import ContentType
        from documentos.models import Documento

        def adjuntar(nombre, **extra):
            return Documento.objects.create(
                empresa=self.empresa, content_type=ContentType.objects.get_for_model(self.account),
                object_id=self.account.pk, titulo=nombre, nombre_original="ejemplo.txt",
                extension="txt", tamano_bytes=4, archivo=SimpleUploadedFile("ejemplo.txt", b"demo"), **extra,
            )

        visible = adjuntar("Archivo autorizado")
        reservado = adjuntar("Archivo restringido", confidencial=True)
        archivo = reverse("documentos:descargar", args=[visible.pk])
        privado = reverse("documentos:descargar", args=[reservado.pk])
        actor = User.objects.create_user("lector-de-cartera")
        Empresa.objects.create(usuario=actor, nombre="Otra entidad de prueba", modulo_compras=True)
        permisos = Permission.objects.filter(codename__in=["view_documento", "view_cuentaporpagarenterprise"])
        actor.user_permissions.set(permisos)
        self.client.force_login(actor)
        self.assertEqual(self.client.get(archivo, {"empresa": self.empresa.pk}).status_code, 404)
        self.user.user_permissions.clear()
        self.user.user_permissions.add(permisos.get(codename="view_cuentaporpagarenterprise"))
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(detail(self.account)), visible.titulo)
        self.assertEqual(self.client.get(archivo).status_code, 404)
        self.user.user_permissions.set(permisos)
        self.client.force_login(self.user)
        before = huella()
        page = self.client.get(detail(self.account))
        self.assertContains(page, archivo)
        self.assertNotContains(page, reservado.titulo)
        self.assertNotContains(page, visible.archivo.name)
        self.assertEqual(self.client.get(privado).status_code, 404)
        response = self.client.get(archivo)
        self.assertEqual(response.status_code, 200)
        # El cliente de Django cierra el FileResponse al agotar el iterador.
        self.assertEqual(b"".join(response.streaming_content), b"demo")
        self.assertTrue(response.closed)
        self.assertEqual(huella(), before)
