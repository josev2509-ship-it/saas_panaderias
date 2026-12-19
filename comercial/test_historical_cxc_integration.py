from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.legacy_cxc import cancelar_cxc_factura_historica, crear_cxc_factura_historica, simular_conciliacion_facturas_historicas
from comercial.application.o2c_full import aplicar_cobro, registrar_cobro, solicitar_factoring
from comercial.api.cxc import estado_cuenta
from comercial.models import Cliente, CuentaPorCobrar, FacturaVenta, NotaCreditoVenta, NotaDebitoVenta
from conduces.models import ComprobanteFiscal, Empresa, Factura
from core.application.operation_context import OperationContext


class HistoricalCxCIntegrationTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user=User.objects.create_superuser("hist-owner","hist@example.invalid","x")
        cls.other_user=User.objects.create_superuser("hist-other","hist-other@example.invalid","x")
        cls.empresa=Empresa.objects.create(usuario=cls.user,nombre="Histórica")
        cls.other=Empresa.objects.create(usuario=cls.other_user,nombre="Otra")
        moneda=Moneda.objects.create(codigo="DOP",nombre="Peso",simbolo="RD$")
        cls.me=MonedaEmpresa.objects.create(empresa=cls.empresa,moneda=moneda,es_base=True)
        cls.ome=MonedaEmpresa.objects.create(empresa=cls.other,moneda=moneda,es_base=True)
        cls.cliente=Cliente.objects.create(empresa=cls.empresa,codigo="CLI-H",tipo_cliente=Cliente.Tipo.INSTITUCION_GUBERNAMENTAL,nombre_comercial="Institución",rnc_cedula="401-50561-4",condicion_pago=Cliente.CondicionPago.CREDITO,dias_credito=30,moneda_comercial=cls.me,creado_por=cls.user)
        cls.otro_cliente=Cliente.objects.create(empresa=cls.other,codigo="CLI-O",tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,nombre_comercial="Otro",rnc_cedula="101000001",condicion_pago=Cliente.CondicionPago.CREDITO,moneda_comercial=cls.ome,creado_por=cls.other_user)

    def historica(self,numero="B1500000001",estado="emitida",empresa=None,total="1000",rnc="401-50561-4",pk=None):
        empresa=empresa or self.empresa;hoy=timezone.localdate();cf=ComprobanteFiscal.objects.create(empresa=empresa,tipo="B15",ncf=numero,fecha_validez=hoy+timedelta(days=30),usado=True)
        return Factura.objects.create(pk=pk,empresa=empresa,comprobante=cf,cliente_nombre="Institución",cliente_rnc=rnc,fecha_factura=hoy,fecha_inicio=hoy,fecha_fin=hoy,total=total,estado=estado)

    def o2c(self,numero="O2C-1",total="1000",pk=None):
        hoy=timezone.localdate();f=FacturaVenta.objects.create(pk=pk,empresa=self.empresa,numero=numero,cliente=self.cliente,moneda=self.me,fecha=hoy,vence_el=hoy+timedelta(days=30),estado="EMITIDA",total=total,creado_por=self.user)
        c=CuentaPorCobrar.objects.create(empresa=self.empresa,factura=f,cliente=self.cliente,moneda=self.me,fecha_emision=hoy,fecha_vencimiento=f.vence_el,monto_original=total,saldo=total,creado_por=self.user)
        return f,c

    def test_01_factura_historica_nueva_crea_cxc_y_cargo(self):
        f=self.historica();c,creada=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user)
        self.assertTrue(creada);self.assertEqual((c.origen,c.cliente,c.saldo),("TRADICIONAL",self.cliente,Decimal("1000")));self.assertEqual(c.movimientos.get().tipo,"CARGO");ctx=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="hist-cobro");r=registrar_cobro(context=ctx,cliente=self.cliente,moneda=self.me,monto=100,metodo="EFECTIVO");aplicar_cobro(context=ctx,recibo_id=r.pk,cuenta_id=c.pk,monto=100);c.refresh_from_db();self.assertEqual(c.saldo,Decimal("900"))

    def test_02_factura_o2c_permanece_visible(self):
        f,c=self.o2c();self.assertEqual((c.origen,c.documento,c.numero_documento),("O2C",f,f.numero))

    def test_03_factura_historica_previa_aparece_en_simulacion(self):
        f=self.historica();r=simular_conciliacion_facturas_historicas(empresa=self.empresa)[0];self.assertEqual((r.factura_id,r.estado,r.saldo_propuesto),(f.pk,"PROPUESTA",Decimal("1000")))

    def test_04_cobro_parcial_y_total_permanecen_consultables(self):
        _,c=self.o2c();ctx=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="p");r=registrar_cobro(context=ctx,cliente=self.cliente,moneda=self.me,monto=400,metodo="EFECTIVO");aplicar_cobro(context=ctx,recibo_id=r.pk,cuenta_id=c.pk,monto=400);c.refresh_from_db();self.assertEqual(c.saldo,Decimal("600"));r=registrar_cobro(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="t"),cliente=self.cliente,moneda=self.me,monto=600,metodo="EFECTIVO");aplicar_cobro(context=ctx,recibo_id=r.pk,cuenta_id=c.pk,monto=600);c.refresh_from_db();self.assertEqual((c.saldo,c.estado),(Decimal("0"),"COBRADA"))

    def test_05_factura_anulada_no_crea_deuda(self):
        f=self.historica(estado="anulada");c,creada=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);self.assertIsNone(c);self.assertFalse(creada)

    def test_06_notas_vigentes_ajustan_sin_cambiar_original(self):
        f,c=self.o2c();NotaCreditoVenta.objects.create(empresa=self.empresa,numero="NC",factura=f,moneda=self.me,motivo="NC",estado="EMITIDA",total=100);NotaDebitoVenta.objects.create(empresa=self.empresa,numero="ND",factura=f,moneda=self.me,motivo="ND",estado="EMITIDA",total=50);self.client.force_login(self.user);response=self.client.get(reverse("comercial:o2c_full_lista",args=["cxc"]));self.assertEqual(response.context["filas"][0]["ajustado"],Decimal("950"));c.refresh_from_db();self.assertEqual(c.monto_original,Decimal("1000"))

    def test_07_factoring_no_se_trata_como_cobro(self):
        _,c=self.o2c();solicitar_factoring(context=OperationContext(empresa=self.empresa,usuario=self.user),cuenta_id=c.pk,factor="Factor",porcentaje=80);c.refresh_from_db();self.assertEqual(c.saldo,Decimal("1000"));self.assertFalse(c.aplicaciones.exists())

    def test_08_conciliacion_y_creacion_repetidas_no_duplican(self):
        f=self.historica();self.assertEqual(len(simular_conciliacion_facturas_historicas(empresa=self.empresa)),1);self.assertEqual(CuentaPorCobrar.objects.count(),0);a,_=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);b,creada=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);self.assertEqual(a.pk,b.pk);self.assertFalse(creada)

    def test_09_ids_iguales_de_modelos_no_se_confunden(self):
        pk_compartido = max(
            Factura.objects.order_by("-pk").values_list("pk", flat=True).first() or 0,
            FacturaVenta.objects.order_by("-pk").values_list("pk", flat=True).first() or 0,
        ) + 1
        h = self.historica(pk=pk_compartido, total="1000")
        o, c = self.o2c(pk=pk_compartido, total="2000")
        hc, creada = crear_cxc_factura_historica(factura_id=h.pk, usuario=self.user)
        self.assertTrue(creada)
        self.assertEqual(h.pk, o.pk)
        self.assertNotEqual(hc.pk, c.pk)
        self.assertEqual(hc.factura_historica_id, h.pk)
        self.assertIsNone(hc.factura_id)
        self.assertEqual(c.factura_id, o.pk)
        self.assertIsNone(c.factura_historica_id)
        self.assertEqual((hc.origen, c.origen), ("TRADICIONAL", "O2C"))
        self.assertEqual(hc.documento, h)
        self.assertEqual(c.documento, o)

        ctx = OperationContext(
            empresa=self.empresa, usuario=self.user, clave_idempotente="origenes-mismo-pk"
        )
        recibo = registrar_cobro(
            context=ctx, cliente=self.cliente, moneda=self.me,
            monto=Decimal("100"), metodo="EFECTIVO",
        )
        aplicar_cobro(
            context=ctx, recibo_id=recibo.pk, cuenta_id=hc.pk, monto=Decimal("100")
        )
        hc.refresh_from_db()
        c.refresh_from_db()
        self.assertEqual(hc.saldo, Decimal("900"))
        self.assertEqual(c.saldo, Decimal("2000"))
        self.assertEqual(recibo.aplicaciones.get().cuenta_id, hc.pk)
        self.assertFalse(c.aplicaciones.exists())

    def test_10_paginacion_supera_cien_registros(self):
        hoy=timezone.localdate();facturas=[FacturaVenta(empresa=self.empresa,numero=f"P-{i:03}",cliente=self.cliente,moneda=self.me,fecha=hoy,vence_el=hoy,estado="EMITIDA",total=1,creado_por=self.user) for i in range(101)];FacturaVenta.objects.bulk_create(facturas);CuentaPorCobrar.objects.bulk_create([CuentaPorCobrar(empresa=self.empresa,factura=f,cliente=self.cliente,moneda=self.me,fecha_emision=hoy,fecha_vencimiento=hoy,monto_original=1,saldo=1,creado_por=self.user) for f in FacturaVenta.objects.filter(numero__startswith="P-")]);self.client.force_login(self.user);r=self.client.get(reverse("comercial:o2c_full_lista",args=["cxc"]));self.assertEqual(len(r.context["pagina"]),25);self.assertEqual(r.context["pagina"].paginator.count,101);self.assertTrue(r.context["pagina"].has_next())

    def test_11_aislamiento_multiempresa_y_permiso(self):
        f=self.historica(empresa=self.other,rnc="101000001");crear_cxc_factura_historica(factura_id=f.pk,usuario=self.other_user);self.client.force_login(self.user);r=self.client.get(reverse("comercial:o2c_full_lista",args=["cxc"]));self.assertNotContains(r,f.comprobante.ncf)

    def test_12_comando_es_solo_simulacion(self):
        self.historica();salida=StringIO();call_command("conciliar_facturas_historicas_cxc",empresa=self.empresa.pk,stdout=salida);self.assertIn("No se modificaron datos",salida.getvalue());self.assertEqual(CuentaPorCobrar.objects.count(),0)

    def test_13_no_inventa_vencimiento_y_api_admite_origen_historico(self):
        self.cliente.dias_credito=0;self.cliente.save(update_fields=["dias_credito"]);f=self.historica();c,_=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);self.assertIsNone(c.fecha_vencimiento);self.assertEqual(estado_cuenta(empresa=self.empresa,cliente_id=self.cliente.pk)[0]["factura"],f.comprobante.ncf)

    def test_14_factoring_historico_no_es_cobro(self):
        f=self.historica();c,_=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);cesion=solicitar_factoring(context=OperationContext(empresa=self.empresa,usuario=self.user),cuenta_id=c.pk,factor="Factor histórico",porcentaje=80);self.assertEqual((cesion.tasa_cambio,cesion.dimensiones),(Decimal("1"),{}));c.refresh_from_db();self.assertEqual(c.saldo,Decimal("1000"));self.assertFalse(c.aplicaciones.exists())

    def test_15_anulacion_historica_cancela_cxc_sin_alterar_ncf(self):
        f=self.historica();ncf=f.comprobante.ncf;c,_=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);cancelar_cxc_factura_historica(factura_id=f.pk,usuario=self.user);c.refresh_from_db();f.refresh_from_db();self.assertEqual((c.estado,c.saldo,f.comprobante.ncf),("CANCELADA",Decimal("0"),ncf));self.assertTrue(c.movimientos.filter(tipo="REVERSO").exists())

    def test_16_anulacion_con_cobro_activo_se_bloquea(self):
        f=self.historica();c,_=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);ctx=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="pago-activo");r=registrar_cobro(context=ctx,cliente=self.cliente,moneda=self.me,monto=100,metodo="EFECTIVO");aplicar_cobro(context=ctx,recibo_id=r.pk,cuenta_id=c.pk,monto=100)
        with self.assertRaisesMessage(ValidationError,"reviértalos"):cancelar_cxc_factura_historica(factura_id=f.pk,usuario=self.user)

    def test_17_ecf_incompleto_no_crea_cxc(self):
        f=self.historica();f.es_electronica=True;f.encf="E310000000001";f.save(update_fields=["es_electronica","encf"]);c,creada=crear_cxc_factura_historica(factura_id=f.pk,usuario=self.user);self.assertIsNone(c);self.assertFalse(creada)

    def test_18_listado_historico_conserva_original_y_no_duplica_deuda(self):
        factura = self.historica()
        cuenta, creada = crear_cxc_factura_historica(factura_id=factura.pk, usuario=self.user)
        repetida, creada_repetida = crear_cxc_factura_historica(
            factura_id=factura.pk, usuario=self.user,
        )
        self.assertTrue(creada)
        self.assertFalse(creada_repetida)
        self.assertEqual(repetida.pk, cuenta.pk)
        self.client.force_login(self.user)
        for etapa, importe, cobrado, saldo in (
            ("inicial", "0", "0", "1000"),
            ("parcial", "400", "400", "600"),
            ("total", "600", "1000", "0"),
        ):
            with self.subTest(etapa=etapa):
                if Decimal(importe):
                    contexto = OperationContext(
                        empresa=self.empresa, usuario=self.user,
                        clave_idempotente=f"{self._testMethodName}:{etapa}",
                    )
                    recibo = registrar_cobro(
                        context=contexto, cliente=self.cliente, moneda=self.me,
                        monto=Decimal(importe), metodo="EFECTIVO",
                    )
                    aplicar_cobro(
                        context=contexto, recibo_id=recibo.pk, cuenta_id=cuenta.pk,
                        monto=Decimal(importe),
                    )
                cuenta.refresh_from_db()
                antes = (
                    cuenta.monto_original, cuenta.saldo, cuenta.estado,
                    cuenta.movimientos.count(), cuenta.aplicaciones.count(),
                )
                listado = self.client.get(reverse("comercial:o2c_full_lista", args=["cxc"]))
                self.assertEqual(listado.status_code, 200)
                self.assertEqual(len(listado.context["filas"]), 1)
                fila = listado.context["filas"][0]
                self.assertEqual(fila["cuenta"].pk, cuenta.pk)
                self.assertEqual(fila["cuenta"].origen, "TRADICIONAL")
                self.assertEqual(
                    (
                        fila["original"], fila["creditos"], fila["debitos"],
                        fila["ajustado"], fila["cobros"], fila["cuenta"].saldo,
                    ),
                    (
                        Decimal("1000"), Decimal("0"), Decimal("0"),
                        Decimal("1000"), Decimal(cobrado), Decimal(saldo),
                    ),
                )
                detalle = self.client.get(reverse("comercial:cxc_detalle", args=[cuenta.pk]))
                self.assertEqual(detalle.status_code, 200)
                self.assertEqual(detalle.context["cuenta"].saldo, Decimal(saldo))
                cuenta.refresh_from_db()
                self.assertEqual(
                    (
                        cuenta.monto_original, cuenta.saldo, cuenta.estado,
                        cuenta.movimientos.count(), cuenta.aplicaciones.count(),
                    ),
                    antes,
                )
                self.assertEqual(
                    CuentaPorCobrar.objects.filter(empresa=self.empresa).count(), 1,
                )
        factura.refresh_from_db()
        self.assertEqual(factura.total, Decimal("1000"))
        self.assertEqual(factura.comprobante.ncf, "B1500000001")
        self.assertFalse(NotaCreditoVenta.objects.filter(empresa=self.empresa).exists())
        self.assertFalse(NotaDebitoVenta.objects.filter(empresa=self.empresa).exists())
        self.assertFalse(FacturaVenta.objects.filter(empresa=self.empresa).exists())
