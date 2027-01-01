from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.invoice_finance import resumen_financiero_factura
from comercial.application.note_cancellation import (
    autorizar_anulacion_nota,
    ejecutar_anulacion_nota,
    solicitar_anulacion_nota,
)
from comercial.application.o2c_full import aplicar_cobro, emitir_nota_venta, registrar_cobro, registrar_movimiento_factoring, solicitar_factoring
from comercial.models import Cliente, CuentaPorCobrar, FacturaVenta, MovimientoFactoring, NotaCreditoVenta, NotaDebitoVenta
from conduces.models import Empresa
from core.application.operation_context import OperationContext


class InvoiceFinancialManagementTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user=User.objects.create_superuser("fin-owner","fin@example.invalid","x")
        cls.other_user=User.objects.create_superuser("fin-other","other-fin@example.invalid","x")
        cls.approver=User.objects.create_superuser("fin-approver","approver-fin@example.invalid","x")
        cls.empresa=Empresa.objects.create(usuario=cls.user,nombre="Finanzas")
        cls.other=Empresa.objects.create(usuario=cls.other_user,nombre="Otro tenant")
        moneda=Moneda.objects.create(codigo="DOP",nombre="Peso",simbolo="RD$")
        cls.me=MonedaEmpresa.objects.create(empresa=cls.empresa,moneda=moneda,es_base=True)
        cls.ome=MonedaEmpresa.objects.create(empresa=cls.other,moneda=moneda,es_base=True)
        cls.cliente=Cliente.objects.create(empresa=cls.empresa,codigo="F1",tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,nombre_comercial="Cliente",condicion_pago=Cliente.CondicionPago.CREDITO,moneda_comercial=cls.me,creado_por=cls.user)
        cls.otro_cliente=Cliente.objects.create(empresa=cls.other,codigo="F2",tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,nombre_comercial="Otro",condicion_pago=Cliente.CondicionPago.CREDITO,moneda_comercial=cls.ome,creado_por=cls.other_user)

    def setUp(self):
        self.ctx=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente=self._testMethodName)

    def factura(self,numero="F-1",total="1000",empresa=None,cliente=None,moneda=None):
        empresa=empresa or self.empresa;cliente=cliente or self.cliente;moneda=moneda or self.me;hoy=timezone.localdate()
        f=FacturaVenta.objects.create(empresa=empresa,numero=numero,cliente=cliente,moneda=moneda,fecha=hoy,vence_el=hoy+timedelta(days=30),estado="EMITIDA",subtotal=total,total=total,creado_por=self.user)
        CuentaPorCobrar.objects.create(empresa=empresa,factura=f,cliente=cliente,moneda=moneda,fecha_emision=hoy,fecha_vencimiento=f.vence_el,monto_original=total,saldo=total,creado_por=self.user)
        return f

    def test_01_factura_sin_movimientos(self):
        f=self.factura();_,r=resumen_financiero_factura(empresa=self.empresa,factura_id=f.pk)
        self.assertEqual((r.importe_original,r.importe_ajustado,r.cobros_aplicados,r.saldo_cxc),(Decimal("1000"),Decimal("1000"),Decimal("0"),Decimal("1000")))

    def test_02_cobro_parcial_y_total_sin_duplicidad(self):
        f=self.factura();recibo=registrar_cobro(context=self.ctx,cliente=self.cliente,moneda=self.me,monto=400,metodo="TRANSFERENCIA");aplicar_cobro(context=self.ctx,recibo_id=recibo.pk,cuenta_id=f.cuenta_cobrar.pk,monto=400)
        _,r=resumen_financiero_factura(empresa=self.empresa,factura_id=f.pk);self.assertEqual((r.cobros_aplicados,r.saldo_cxc),(Decimal("400"),Decimal("600")))
        recibo2=registrar_cobro(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="total"),cliente=self.cliente,moneda=self.me,monto=600,metodo="TRANSFERENCIA");aplicar_cobro(context=self.ctx,recibo_id=recibo2.pk,cuenta_id=f.cuenta_cobrar.pk,monto=600)
        _,r=resumen_financiero_factura(empresa=self.empresa,factura_id=f.pk);self.assertEqual((r.cobros_aplicados,r.saldo_cxc),(Decimal("1000"),Decimal("0")))

    def test_03_notas_vigentes_y_anuladas(self):
        f=self.factura();NotaCreditoVenta.objects.create(empresa=self.empresa,numero="NC1",factura=f,moneda=self.me,motivo="A",estado="EMITIDA",total=200,creado_por=self.user);NotaCreditoVenta.objects.create(empresa=self.empresa,numero="NC2",factura=f,moneda=self.me,motivo="B",estado="ANULADA",total=90,creado_por=self.user);NotaDebitoVenta.objects.create(empresa=self.empresa,numero="ND1",factura=f,moneda=self.me,motivo="C",estado="EMITIDA",total=50,creado_por=self.user)
        _,r=resumen_financiero_factura(empresa=self.empresa,factura_id=f.pk);self.assertEqual((r.notas_credito,r.notas_debito,r.importe_ajustado),(Decimal("200"),Decimal("50"),Decimal("850")))

    def test_04_factoring_anticipo_fijo(self):
        f=self.factura();c=solicitar_factoring(context=self.ctx,cuenta_id=f.cuenta_cobrar.pk,factor="Factor",monto=800,modalidad_anticipo="MONTO_FIJO",monto_anticipo=600)
        self.assertEqual((c.base_anticipo,c.monto_anticipo_acordado,c.porcentaje_anticipo),(Decimal("800"),Decimal("600"),Decimal("75.00")))

    def test_05_factoring_anticipo_porcentaje(self):
        f=self.factura();c=solicitar_factoring(context=self.ctx,cuenta_id=f.cuenta_cobrar.pk,factor="Factor",monto=800,modalidad_anticipo="PORCENTAJE",porcentaje=80)
        self.assertEqual(c.monto_anticipo_acordado,Decimal("640.00"))

    def test_06_depositos_pago_estado_y_liberacion_son_distintos(self):
        f=self.factura();c=solicitar_factoring(context=self.ctx,cuenta_id=f.cuenta_cobrar.pk,factor="Factor",monto=800,porcentaje=80);c.retencion=50;c.save(update_fields=["retencion"])
        for clave,tipo,monto in (("d1","DEPOSITO",300),("d2","DEPOSITO",250),("pe","PAGO_ESTADO",800),("lr","LIBERACION_RESERVA",50)):
            registrar_movimiento_factoring(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente=clave),cesion_id=c.pk,tipo=tipo,monto=monto)
        c.refresh_from_db();self.assertEqual((c.neto_recibido,c.monto_pagado_estado,c.monto_liberado,c.estado),(Decimal("550"),Decimal("800"),Decimal("50"),"PAGADA_ESTADO"))
        self.assertFalse(c.cierres.exists())

    def test_07_movimiento_factoring_idempotente(self):
        f=self.factura();c=solicitar_factoring(context=self.ctx,cuenta_id=f.cuenta_cobrar.pk,factor="Factor",porcentaje=80)
        ctx=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="deposito-unico");a=registrar_movimiento_factoring(context=ctx,cesion_id=c.pk,tipo="DEPOSITO",monto=100);b=registrar_movimiento_factoring(context=ctx,cesion_id=c.pk,tipo="DEPOSITO",monto=100)
        self.assertEqual(a.pk,b.pk);self.assertEqual(MovimientoFactoring.objects.count(),1)

    def test_08_factoring_bloquea_notas(self):
        f=self.factura();solicitar_factoring(context=self.ctx,cuenta_id=f.cuenta_cobrar.pk,factor="Factor",porcentaje=80)
        with self.assertRaisesMessage(ValidationError,"factoring activa"):emitir_nota_venta(context=self.ctx,tipo="CREDITO",factura_id=f.pk,motivo="A",monto=10)

    def test_09_detalle_y_aislamiento_multiempresa(self):
        f=self.factura();otro=self.factura("O-1",empresa=self.other,cliente=self.otro_cliente,moneda=self.ome);self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("comercial:factura_financiera",args=[f.pk])).status_code,200)
        self.assertEqual(self.client.get(reverse("comercial:factura_financiera",args=[otro.pk])).status_code,404)

    def test_10_post_cross_tenant_no_modifica(self):
        otro=self.factura("O-1",empresa=self.other,cliente=self.otro_cliente,moneda=self.ome);self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse("comercial:factura_cobrar",args=[otro.pk]),{"monto":"10","metodo":"EFECTIVO"}).status_code,404);otro.cuenta_cobrar.refresh_from_db();self.assertEqual(otro.cuenta_cobrar.saldo,Decimal("1000"))

    def test_11_factura_original_permanece_inmutable(self):
        f=self.factura();f.refresh_from_db();original=(f.total,f.ncf);r=registrar_cobro(context=self.ctx,cliente=self.cliente,moneda=self.me,monto=100,metodo="EFECTIVO");aplicar_cobro(context=self.ctx,recibo_id=r.pk,cuenta_id=f.cuenta_cobrar.pk,monto=100);f.refresh_from_db();self.assertEqual((f.total,f.ncf),original)

    def _factura_con_nc_y_nd_emitidas(self):
        factura = self.factura()
        emitir_nota_venta(
            context=self.ctx, tipo="CREDITO", factura_id=factura.pk,
            motivo="Ajuste de crédito", monto=Decimal("100"),
        )
        emitir_nota_venta(
            context=self.ctx, tipo="DEBITO", factura_id=factura.pk,
            motivo="Cargo adicional", monto=Decimal("25"),
        )
        return factura

    def _assert_cuadre_listado_y_detalle(
        self, factura, *, cobrado, saldo, creditos="100", debitos="25", ajustado="925",
    ):
        factura.refresh_from_db()
        cuenta = CuentaPorCobrar.objects.get(factura=factura)
        antes = (
            cuenta.monto_original, cuenta.saldo, cuenta.estado,
            cuenta.movimientos.count(), cuenta.aplicaciones.count(),
        )
        original = (factura.total, factura.ncf)
        self.client.force_login(self.user)
        listado = self.client.get(reverse("comercial:o2c_full_lista", args=["cxc"]))
        self.assertEqual(listado.status_code, 200)
        filas = [fila for fila in listado.context["filas"] if fila["cuenta"].pk == cuenta.pk]
        self.assertEqual(len(filas), 1)
        fila = filas[0]
        esperado = (
            Decimal("1000"), Decimal(creditos), Decimal(debitos), Decimal(ajustado),
            Decimal(cobrado), Decimal(saldo),
        )
        self.assertEqual(
            (
                fila["original"], fila["creditos"], fila["debitos"],
                fila["ajustado"], fila["cobros"], fila["cuenta"].saldo,
            ),
            esperado,
        )
        detalle = self.client.get(reverse("comercial:factura_financiera", args=[factura.pk]))
        self.assertEqual(detalle.status_code, 200)
        resumen = detalle.context["resumen"]
        self.assertEqual(
            (
                resumen.importe_original, resumen.notas_credito, resumen.notas_debito,
                resumen.importe_ajustado, resumen.cobros_aplicados, resumen.saldo_cxc,
            ),
            esperado,
        )
        cuenta.refresh_from_db()
        factura.refresh_from_db()
        self.assertEqual(
            (
                cuenta.monto_original, cuenta.saldo, cuenta.estado,
                cuenta.movimientos.count(), cuenta.aplicaciones.count(),
            ),
            antes,
        )
        self.assertEqual((factura.total, factura.ncf), original)
        self.assertEqual(CuentaPorCobrar.objects.filter(factura=factura).count(), 1)

    def test_12_listado_y_detalle_no_duplican_nd_emitida(self):
        factura = self._factura_con_nc_y_nd_emitidas()
        cuenta = CuentaPorCobrar.objects.get(factura=factura)
        self.assertEqual(cuenta.monto_original, Decimal("1025"))
        self.assertEqual(cuenta.saldo, Decimal("925"))
        self._assert_cuadre_listado_y_detalle(factura, cobrado="0", saldo="925")

    def test_13_listado_y_detalle_excluyen_notas_anuladas_y_borradores(self):
        factura = self._factura_con_nc_y_nd_emitidas()
        for modelo, prefijo in ((NotaCreditoVenta, "NC"), (NotaDebitoVenta, "ND")):
            for estado in ("ANULADA", "BORRADOR"):
                modelo.objects.create(
                    empresa=self.empresa, numero=f"{prefijo}-{estado}", factura=factura,
                    moneda=self.me, motivo="Registro sin efecto vigente", estado=estado,
                    total=Decimal("70"), creado_por=self.user,
                )
        self._assert_cuadre_listado_y_detalle(factura, cobrado="0", saldo="925")

    def test_14_cuadre_con_notas_y_cobros_parcial_y_total(self):
        factura = self._factura_con_nc_y_nd_emitidas()
        cuenta = CuentaPorCobrar.objects.get(factura=factura)
        for clave, importe, cobrado, saldo in (
            ("parcial", "400", "400", "525"),
            ("total", "525", "925", "0"),
        ):
            with self.subTest(etapa=clave):
                contexto = OperationContext(
                    empresa=self.empresa, usuario=self.user,
                    clave_idempotente=f"{self._testMethodName}:{clave}",
                )
                recibo = registrar_cobro(
                    context=contexto, cliente=self.cliente, moneda=self.me,
                    monto=Decimal(importe), metodo="EFECTIVO",
                )
                aplicar_cobro(
                    context=contexto, recibo_id=recibo.pk, cuenta_id=cuenta.pk,
                    monto=Decimal(importe),
                )
                self._assert_cuadre_listado_y_detalle(factura, cobrado=cobrado, saldo=saldo)
        cuenta.refresh_from_db()
        self.assertEqual(cuenta.estado, "COBRADA")

    def test_15_cuadre_1000_menos_nc_100_mas_nd_25_y_anulaciones_idempotentes(self):
        factura = self._factura_con_nc_y_nd_emitidas()
        credito = NotaCreditoVenta.objects.get(factura=factura, estado="EMITIDA")
        debito = NotaDebitoVenta.objects.get(factura=factura, estado="EMITIDA")
        self._assert_cuadre_listado_y_detalle(factura, cobrado="0", saldo="925")

        solicitud_nc = solicitar_anulacion_nota(
            context=OperationContext(
                empresa=self.empresa, usuario=self.user,
                clave_idempotente=f"{self._testMethodName}:solicitud-nc",
            ),
            tipo="CREDITO", nota_id=credito.pk, motivo="Corregir crédito",
        )
        autorizar_anulacion_nota(
            context=OperationContext(empresa=self.empresa, usuario=self.approver),
            solicitud_id=solicitud_nc.pk,
        )
        ejecutar_anulacion_nota(
            context=OperationContext(empresa=self.empresa, usuario=self.user),
            solicitud_id=solicitud_nc.pk,
        )
        self._assert_cuadre_listado_y_detalle(
            factura, cobrado="0", saldo="1025", creditos="0", ajustado="1025",
        )
        movimientos_tras_nc = factura.cuenta_cobrar.movimientos.count()

        ejecutar_anulacion_nota(
            context=OperationContext(empresa=self.empresa, usuario=self.user),
            solicitud_id=solicitud_nc.pk,
        )
        self._assert_cuadre_listado_y_detalle(
            factura, cobrado="0", saldo="1025", creditos="0", ajustado="1025",
        )
        self.assertEqual(factura.cuenta_cobrar.movimientos.count(), movimientos_tras_nc)

        solicitud_nd = solicitar_anulacion_nota(
            context=OperationContext(
                empresa=self.empresa, usuario=self.user,
                clave_idempotente=f"{self._testMethodName}:solicitud-nd",
            ),
            tipo="DEBITO", nota_id=debito.pk, motivo="Corregir débito",
        )
        autorizar_anulacion_nota(
            context=OperationContext(empresa=self.empresa, usuario=self.approver),
            solicitud_id=solicitud_nd.pk,
        )
        ejecutar_anulacion_nota(
            context=OperationContext(empresa=self.empresa, usuario=self.user),
            solicitud_id=solicitud_nd.pk,
        )
        self._assert_cuadre_listado_y_detalle(
            factura, cobrado="0", saldo="1000", creditos="0", debitos="0", ajustado="1000",
        )
        factura.refresh_from_db()
        self.assertEqual(factura.total, Decimal("1000"))
