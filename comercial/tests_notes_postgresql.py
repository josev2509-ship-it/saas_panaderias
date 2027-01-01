from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from unittest import SkipTest, mock

from django.contrib.auth.models import User
from django.db import connection, connections
from django.test import TransactionTestCase

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.o2c_full import emitir_nota_venta
from comercial.models import Cliente, CuentaPorCobrar, DetalleFacturaVenta, DetalleNotaCreditoVenta, FacturaVenta, NotaCreditoVenta
from conduces.models import ComprobanteFiscal, Empresa
from core.application.operation_context import OperationContext


class NotesPostgreSQLConcurrencyTest(TransactionTestCase):
    """Pruebas de bloqueo real; SQLite no representa select_for_update."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connection.vendor != "postgresql":raise SkipTest("Requiere una base PostgreSQL aislada.")

    def setUp(self):
        self.user=User.objects.create_user("notes-pg")
        self.empresa=Empresa.objects.create(usuario=self.user,nombre="Notas PostgreSQL")
        moneda=Moneda.objects.create(codigo="DOP",nombre="Peso",simbolo="RD$")
        self.moneda=MonedaEmpresa.objects.create(empresa=self.empresa,moneda=moneda,es_base=True)
        cliente=Cliente.objects.create(empresa=self.empresa,codigo="PG",tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,nombre_comercial="Cliente",condicion_pago=Cliente.CondicionPago.CREDITO,moneda_comercial=self.moneda,creado_por=self.user)
        self.factura=FacturaVenta.objects.create(empresa=self.empresa,numero="FV-PG",cliente=cliente,moneda=self.moneda,fecha=date.today(),vence_el=date.today()+timedelta(days=30),ncf="B1500000001",estado="EMITIDA",subtotal=1000,impuesto=180,total=1180,creado_por=self.user)
        self.detalle=DetalleFacturaVenta.objects.create(factura=self.factura,descripcion="Producto",cantidad=10,precio=100,impuesto=180,total=1180)
        CuentaPorCobrar.objects.create(empresa=self.empresa,factura=self.factura,cliente=cliente,moneda=self.moneda,fecha_emision=date.today(),fecha_vencimiento=self.factura.vence_el,monto_original=1180,saldo=1180,creado_por=self.user)
        for ncf in ("B0400000001","B0400000002"):ComprobanteFiscal.objects.create(empresa=self.empresa,tipo="B04",ncf=ncf,fecha_validez=date.today()+timedelta(days=30))

    def _parallel(self,callback):
        barrier=Barrier(2)
        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                return callback(index)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:return [f.result() for f in (pool.submit(run,1),pool.submit(run,2))]

    def test_dos_solicitudes_no_reservan_el_mismo_ncf(self):
        def emitir(index):
            empresa=Empresa.objects.get(pk=self.empresa.pk);usuario=User.objects.get(pk=self.user.pk)
            nota=emitir_nota_venta(context=OperationContext(empresa=empresa,usuario=usuario,clave_idempotente=f"pg-{index}"),tipo="CREDITO",factura_id=self.factura.pk,motivo=f"Concurrente {index}",lineas=[{"detalle_id":self.detalle.pk,"cantidad":"1"}])
            return nota.ncf
        ncfs=self._parallel(emitir)
        self.assertEqual(len(set(ncfs)),2);self.assertEqual(ComprobanteFiscal.objects.filter(usado=True).count(),2)

    def test_misma_idempotencia_reserva_un_solo_ncf(self):
        def emitir(_):
            empresa=Empresa.objects.get(pk=self.empresa.pk);usuario=User.objects.get(pk=self.user.pk)
            return emitir_nota_venta(context=OperationContext(empresa=empresa,usuario=usuario,clave_idempotente="pg-misma"),tipo="CREDITO",factura_id=self.factura.pk,motivo="Misma solicitud",lineas=[{"detalle_id":self.detalle.pk,"cantidad":"1"}]).pk
        ids=self._parallel(emitir)
        self.assertEqual(ids[0],ids[1]);self.assertEqual(NotaCreditoVenta.objects.count(),1);self.assertEqual(ComprobanteFiscal.objects.filter(usado=True).count(),1)

    def test_rollback_libera_ncf(self):
        with mock.patch.object(DetalleNotaCreditoVenta.objects,"create",side_effect=RuntimeError("fallo controlado")):
            with self.assertRaises(RuntimeError):emitir_nota_venta(context=OperationContext(empresa=self.empresa,usuario=self.user,clave_idempotente="pg-rollback"),tipo="CREDITO",factura_id=self.factura.pk,motivo="Rollback",lineas=[{"detalle_id":self.detalle.pk,"cantidad":"1"}])
        self.assertFalse(ComprobanteFiscal.objects.filter(usado=True).exists());self.assertFalse(NotaCreditoVenta.objects.exists())
