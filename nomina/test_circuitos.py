from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal as D
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from contabilidad.models import AsientoContable, ReglaContabilizacion
from core.application.operation_context import OperationContext
from tesoreria.models import MovimientoTesoreria

from . import capital, loan_services as loans, payment_services as pagos, remesas
from .models import CobroCapital, PrestamoEmpleado, ReversionDevengo
from .reversion_integral import revertir_devengo
from .test_remesas import Accounts

DIA = date(2026, 12, 31)


class Financiera(Accounts):
    con_auxiliar=True
    def preparar_detalle(self):
        self.es_devengo=self.con_auxiliar and not self._testMethodName.startswith("test_abono_vs_provision_nomina")
        self.loan = loans.prepare_loan(PrestamoEmpleado(
            empresa=self.company, empleado=self.employee, principal=D(1000 if self.es_devengo else 600), cuotas=3,
            fecha=date(2026, 12, 1), estado="ACTIVO"), usuario=self.user)
        if not self.es_devengo:
            return
        self.tercero=600
        from .models import ConceptoNomina, LineaDetalleNomina
        ar=ReglaContabilizacion.objects.get(empresa=self.company,evento="NOMINA_RECONOCIMIENTO")
        ar.configuracion["pasivos_conceptos"]={"PRESTAMO":"1102"}
        ar.save()
        self.payroll.estado = "CERRADA"
        self.payroll.save(update_fields=["estado"])
        self.loan.monto_cuota = 400
        self.loan.save()
        total,rows=loans.provision_payroll_loans(payroll=self.payroll,employee=self.employee)
        self.assertEqual(total,400)
        loans.finalize_payroll_loans(self.payroll)
        quota,=rows
        quota.refresh_from_db()
        for code,value in (("PRESTAMO",400),("TERCERO",600)):
            concept=ConceptoNomina.objects.create(empresa=self.company,codigo=code,nombre=code,tipo="DEDUCCION")
            LineaDetalleNomina.objects.create(detalle=self.detail,concepto=concept,monto=value,
                snapshot=dict(fuente="prestamo",cuota_id=quota.pk,prestamo_id=self.loan.pk) if code=="PRESTAMO" else {})

    def setUp(self):
        super().setUp()
        config = ReglaContabilizacion.objects.get(empresa=self.company, evento="NOMINA_RECONOCIMIENTO")
        config.configuracion["pasivos_conceptos"] = {"PRESTAMO": "1102"}
        config.save()


    def deposit(self, **kw):
        return dict(dict(context=self.context, prestamo=self.loan, monto=D(200), fecha=DIA,
                         cuenta=self.bank, referencia=uuid4().hex, clave=uuid4()), **kw)

    def salario(self, **kw):
        return pagos.register_payment(**dict(dict(context=self.context, obligation=self.due, amount=D(9000),
            date=DIA, method="TRANSFERENCIA", idempotency_key=str(uuid4()), account=self.bank), **kw))

    def auxiliar(self):

        self.assertEqual(AsientoContable.objects.get(pk=self.due.asiento_reconocimiento_id).lineas.get(
            cuenta__codigo="1102").credito,400)
        return dict(context=self.context, nomina=self.payroll, motivo="Devolución acreditada",
                    soporte="Acta LAB-31", retornos={})

    def saldos(self, bank, capital):
        self.bank.refresh_from_db()
        self.loan.refresh_from_db()
        self.assertEqual((self.bank.saldo, self.loan.saldo), (bank, capital))


class CapitalTests(Financiera, TestCase):
    con_auxiliar = False

    def test_pr2_01_abono_unico_en_tres_cierres(self):
        from .models import PeriodoNomina, Nomina

        data = self.deposit(monto=D("100"))
        self.assertEqual(capital.cobrar(**data).pk, capital.cobrar(**data).pk)
        amounts = []
        for i in range(3):
            p = PeriodoNomina.objects.create(
                empresa=self.company, tipo=self.payroll.periodo.tipo,
                desde=date(2027, i + 1, 1), hasta=date(2027, i + 1, 28))
            payroll = Nomina.objects.create(empresa=self.company, periodo=p, numero=f"PARCIAL-{i}")
            for _ in range(2):
                total, rows = loans.provision_payroll_loans(payroll=payroll, employee=self.employee)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].numero, i + 1)
            self.assertEqual(payroll.cuotas_prestamos.count(), 1)
            amounts.append(total)
            loans.finalize_payroll_loans(payroll)
            loans.finalize_payroll_loans(payroll)
        self.loan.refresh_from_db()
        self.assertEqual((amounts, self.loan.saldo), ([100, 200, 200], 0))
        self.assertEqual(self.loan.estado, "PAGADO")
        self.assertEqual(self.loan.cuotas_detalle.filter(estado="APLICADA").count(), 3)
        self.assertEqual(self.loan.abonos_banco.count(), 1)

    def test_pr2_01_abono_posterior_y_reversion(self):
        self.payroll.periodo.hasta = date(2026, 12, 28)
        self.payroll.periodo.save(update_fields=["hasta"])
        loans.provision_payroll_loans(payroll=self.payroll, employee=self.employee)
        loans.finalize_payroll_loans(self.payroll)
        a = capital.cobrar(**self.deposit(monto=D("71.25")))
        self.loan.refresh_from_db()
        self.assertEqual(capital.aplicar_plan(self.loan, 1), (2, D("128.75")))
        capital.deshacer_cobro(context=self.context, cobro=a, motivo="Extorno parcial documentado")
        self.loan.refresh_from_db()
        self.assertEqual(capital.aplicar_plan(self.loan, 1), (2, D("200")))

    def test_html_cobro_recibo_privado_y_salida(self):
        link=reverse("nomina:capital_banco",args=[self.loan.pk])
        detail=reverse("nomina:prestamo_detalle",args=[self.loan.pk])
        self.assertContains(self.client.get(detail),link)
        self.assertContains(self.client.get(link),"Capital pendiente")
        self.assertFalse(CobroCapital.objects.exists())
        data=self.deposit()
        form={k:v for k,v in data.items() if k not in ("context","prestamo","cuenta")}
        self.assertRedirects(self.client.post(link,dict(form,cuenta=self.bank.pk)),link)
        ref=CobroCapital.objects.get()
        url=reverse("nomina:recibo_capital",args=[ref.pk])
        result=self.client.get(url)
        self.assertEqual(result["Cache-Control"],"private, no-store")
        self.assertEqual(result.content,bytes(ref.recibo))
        self.assertRedirects(self.client.post(url,{"motivo":"Retorno acreditado"}),link)
        self.assertEqual(self.client.get(url).content,result.content)
        self.saldos(100000,600)
        CobroCapital.objects.filter(pk=ref.pk).update(recibo=b"sin integridad")
        self.assertEqual(self.client.get(url).status_code,404)
        self.user.is_superuser=False
        self.user.save()
        self.assertEqual(self.client.get(link).status_code,403)
        self.assertEqual(self.client.get(url).status_code,403)
        self.assertEqual(self.client.post(link,form).status_code,403)
        self.client.logout()
        self.assertEqual(self.client.get(link).status_code,302)

    def test_abono_imputa_y_no_redescuenta(self):
        data = self.deposit()
        a = capital.cobrar(**data)
        self.assertEqual(a.pk, capital.cobrar(**data).pk)
        self.saldos(100200, 400)
        self.assertEqual(a.distribucion, [{"cuota": 1, "valor": "200.00"}])
        self.assertTrue(bytes(a.recibo).startswith(b"%PDF"))
        self.assertEqual(a.movimiento.monto, 200)
        self.assertEqual(a.asiento.estado, "CONTABILIZADO")
        self.assertEqual(loans.provision_payroll_loans(payroll=self.payroll, employee=self.employee)[0], 200)
        self.assertEqual(self.loan.cuotas_detalle.get().numero, 2)
        with self.assertRaises(ValidationError):
            capital.deshacer_cobro(context=self.context, cobro=a, motivo="Extorno con cuota reservada")

    def test_parcial_total_y_retorno(self):
        capital.cobrar(**self.deposit(monto="99.63"))
        self.loan.refresh_from_db()
        self.assertEqual(capital.aplicar_plan(self.loan, 0), (1, D("100.37")))
        a = capital.cobrar(**self.deposit(monto="500.37"))
        self.saldos(100600, 0)
        self.assertEqual(loans.provision_payroll_loans(payroll=self.payroll, employee=self.employee)[0], 0)
        for _ in range(2):
            capital.deshacer_cobro(context=self.context, cobro=a, motivo="Defecto documentado LAB")
        self.saldos(D("100099.63"), D("500.37"))
        self.assertEqual(MovimientoTesoreria.objects.count(), 3)

    def test_limites_y_rollback(self):
        with self.assertRaises(ValidationError):
            capital.cobrar(**self.deposit(monto=601))
        with patch("nomina.capital._receipt", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            capital.cobrar(**self.deposit())
        self.saldos(100000, 600)
        self.assertFalse(CobroCapital.objects.exists())
        self.assertFalse(MovimientoTesoreria.objects.exists())


    def test_aislamiento_y_autorizacion_sin_generar_ingreso(self):
        from core.application.operation_context import OperationContext
        u=User.objects.create_user("test-capital-sin-atribuciones")
        bad=OperationContext(empresa=self.company, usuario=u, origen="nomina.capital")
        with self.assertRaises(PermissionDenied):
            capital.cobrar(**self.deposit(context=bad))
        other=self.company.__class__.objects.create(nombre="Empresa B",rnc="101070079",modulo_nomina=True,usuario=u)
        from core.application.operation_context import CrossCompanyViolation
        with self.assertRaises(CrossCompanyViolation):
            OperationContext(empresa=other,usuario=self.user,origen="nomina.capital")
        self.bank.activa=False
        self.bank.save()
        with self.assertRaises(ValidationError):
            capital.cobrar(**self.deposit())
        self.bank.activa=True
        self.bank.moneda.activa=False
        self.bank.moneda.save()
        self.bank.save()
        with self.assertRaises(ValidationError):
            capital.cobrar(**self.deposit())
        self.saldos(100000,600)
        self.assertFalse(CobroCapital.objects.exists())

    def test_clave_monto_y_conciliacion(self):
        data=self.deposit()
        op=capital.cobrar(**data)
        for invalid in (dict(data,monto=D(250)),dict(data,clave=uuid4())):
            with self.assertRaises(ValidationError):
                capital.cobrar(**invalid)
        MovimientoTesoreria.objects.filter(pk=op.movimiento_id).update(conciliado=True)
        with self.assertRaises(ValidationError):
            capital.deshacer_cobro(context=self.context,cobro=op,motivo="Retorno documentado")
        self.saldos(100200,400)


class ReversionTests(Financiera, TestCase):
    def test_formulario_solo_devuelve_con_cada_respaldo(self):
        link=reverse("nomina:expediente", args=[self.payroll.pk])
        req=self.completo()
        self.assertContains(self.client.get(link),"Folio de retorno",count=2)
        self.assertEqual(self.client.post(link,dict(motivo=req["motivo"],soporte=req["soporte"])).status_code,200)
        self.assertFalse(ReversionDevengo.objects.exists())
        result=self.client.post(link,dict(req["retornos"],motivo=req["motivo"],soporte=req["soporte"]))
        self.assertRedirects(result,link)
        self.assertContains(self.client.get(link),"Acta LAB-31")
        self.saldos(100000,1000)

    def completo(self):
        req = self.auxiliar()
        pay = self.salario()
        r = remesas.remitir(**self.data())
        self.saldos(90400, 600)
        req["retornos"] = {f"pago:{pay.pk}": "Devolución laboral", f"remesa:{r.pk}": "Devolución acreedor"}
        return req

    def test_devengo_cuota_tercero_pago_y_reintento(self):
        req = self.completo()
        a = revertir_devengo(**req)
        self.assertEqual(revertir_devengo(**req).pk, a.pk)
        self.saldos(100000, 1000)
        self.due.refresh_from_db()
        self.payroll.refresh_from_db()
        self.assertEqual((self.due.estado, self.payroll.estado), ("REVERSADA", "REVERSADA"))
        self.assertEqual(self.due.saldo_pendiente, D("0.00"))
        self.assertEqual(self.loan.cuotas_detalle.get().estado, "REVERSADA")
        self.assertEqual(len(a.enlaces["aplicaciones"]), 2)
        self.assertEqual(len(a.enlaces["asientos"]), 1)
        self.assertEqual(MovimientoTesoreria.objects.count(), 4)
        self.assertEqual(AsientoContable.objects.count(), 6)
        from django.db.models import Sum
        from contabilidad.models import LineaAsientoContable
        all_lines = LineaAsientoContable.objects.filter(asiento__empresa=self.company)
        aux = all_lines.filter(cuenta__codigo="1102").order_by("asiento_id")
        self.assertCountEqual(aux.values_list("debito", "credito"), [(0,400),(400,0)])
        for code, totals in ((row["cuenta__codigo"],row) for row in all_lines.values("cuenta__codigo").annotate(
                debe=Sum("debito"),haber=Sum("credito"))):
            self.assertEqual(totals["debe"],totals["haber"],code)
        self.assertEqual(self.loan.cuotas_detalle.get().saldo_posterior,600)
        self.assertFalse(self.due.remesas.filter(retorno=None).exists())
        with self.assertRaises(ValidationError):
            self.salario()
        with self.assertRaises(ValidationError):
            remesas.remitir(**self.data())
        self.saldos(100000,1000)

    def test_rechazar_sin_retorno_y_rollback(self):
        req = self.completo()
        with self.assertRaises(ValidationError):
            revertir_devengo(**dict(req, retornos={}))
        with patch("nomina.reversion_integral.auditar", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            revertir_devengo(**req)
        self.saldos(90400, 600)
        self.assertFalse(ReversionDevengo.objects.exists())
        self.assertEqual(MovimientoTesoreria.objects.count(), 2)
        self.assertEqual(AsientoContable.objects.count(), 3)

    def test_rechaza_un_auxiliar_con_descuento_no_reconocible(self):
        req=self.auxiliar()
        self.detail.lineas.filter(concepto__codigo="PRESTAMO").update(snapshot={})
        with self.assertRaises(ValidationError):
            revertir_devengo(**req)
        self.saldos(100000,600)
        self.assertEqual(AsientoContable.objects.count(),1)

    def test_dos_folios_por_distinto_destino_y_permiso(self):
        req=self.completo()
        for refs in (dict.fromkeys(req["retornos"],"Folio idéntico"),dict(req["retornos"],**{"pago:888":"Falso soporte"})):
            with self.assertRaises(ValidationError):
                revertir_devengo(**dict(req,retornos=refs))
        self.user.is_superuser=False
        self.user.save()
        ctx=OperationContext(empresa=self.company,usuario=User.objects.get(pk=self.user.pk),origen="nomina.validacion")
        with self.assertRaises(PermissionDenied):
            revertir_devengo(**dict(req,context=ctx))
        self.assertFalse(ReversionDevengo.objects.exists())
        self.saldos(90400,600)

    def test_conciliado_o_periodo_cerrado_no_compensa(self):
        req=self.completo()
        pay=self.due.pagos.get()
        MovimientoTesoreria.objects.filter(pk=pay.movimiento_tesoreria_id).update(conciliado=True)
        with self.assertRaises(ValidationError):
            revertir_devengo(**req)
        MovimientoTesoreria.objects.filter(pk=pay.movimiento_tesoreria_id).update(conciliado=False)
        from contabilidad.models import PeriodoContable
        PeriodoContable.objects.filter(empresa=self.company).update(estado="CERRADO")
        with self.assertRaises(ValidationError):
            revertir_devengo(**req)
        self.saldos(90400,600)
        self.assertEqual(AsientoContable.objects.count(),3)
        self.assertFalse(ReversionDevengo.objects.exists())



@skipUnlessDBFeature("has_select_for_update")
class Carreras(Financiera,TransactionTestCase):
    def race(self,left,right):
        sync=Barrier(2,timeout=10)

        def job(f):
            connections.close_all()
            try:
                ctx=type(self.context)(empresa=self.company,usuario=User.objects.get(pk=self.user.pk),origen="nomina.prueba")
                sync.wait()
                f(ctx)
                return "hecho"
            except ValidationError:
                return "bloqueado"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(job,[left,right]),["hecho","bloqueado"])

    def test_abono_vs_provision_nomina(self):
        def abono(ctx):
            capital.cobrar(**self.deposit(context=ctx,monto=600))

        def lote(ctx):
            x=loans.provision_payroll_loans(payroll=self.payroll, employee=self.employee)
            if not x[0]:
                raise ValidationError("No hay capital pendiente.")
        self.race(abono,lote)
        self.loan.refresh_from_db()
        self.assertIn((self.loan.saldo,self.loan.cuotas_detalle.count(),CobroCapital.objects.count()),
                      ((0,0,1),(600,1,0)))
        self.assertEqual(MovimientoTesoreria.objects.count(),CobroCapital.objects.count())

    def race_close(self, pago):
        req=self.auxiliar()
        def aplicar(ctx):
            if pago:
                self.salario(context=ctx)
            else:
                remesas.remitir(**self.data(context=ctx))
        self.race(lambda ctx:revertir_devengo(**dict(req,context=ctx)),aplicar)
        self.due.refresh_from_db()
        if self.due.estado=="REVERSADA":
            self.saldos(100000,1000)
            self.assertFalse(MovimientoTesoreria.objects.exists())
            self.assertEqual(AsientoContable.objects.count(),2)
        else:
            self.assertFalse(ReversionDevengo.objects.exists())
            self.saldos(91000 if pago else 99400,600)
            self.assertEqual(MovimientoTesoreria.objects.count(),1)
            self.assertEqual(AsientoContable.objects.count(),2)

    def test_reversion_vs_pago(self):
        self.race_close(True)

    def test_reversion_vs_remesa(self):
        self.race_close(False)
