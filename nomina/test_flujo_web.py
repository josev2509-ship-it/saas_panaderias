from datetime import date
from decimal import Decimal
from uuid import uuid4
from core.application.operation_context import OperationContext

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import (
    Nomina, PeriodoNomina, TipoNomina, PagoNomina, HistorialNomina, ObligacionPagoNomina,
)
from . import test_monthly_biweekly as seed, test_payments_accounting as ledger


def path(name, *ids):
    return reverse('nomina:'+name, args=ids)


def valores(kind=None, n=1, **extra):
    stop = "2028-02-15" if n == 1 else "2028-02-29"
    return dict(dict(tipo=getattr(kind, 'pk', kind), naturaleza="ORDINARIA", quincena=str(n),
        ciclo = "2028-02-01", desde="2028-02-01" if n == 1 else "2028-02-16", hasta=stop,
        corte_novedades = stop, fecha_pago_prevista=stop, calendario_version="LAB-Q"), **extra)


class Panel(TestCase):
    employee = seed.MonthlyBiweeklyPayrollTests.employee

    @classmethod
    def setUpTestData(cls):
        seed.MonthlyBiweeklyPayrollTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.user)
        self.worker = self.employee('NORMAL')
        self.new = path('periodo_crear')

    def step(self, p, action, expected=""):
        u = path("accion_periodo", p.pk, action)
        r = self.client.get(u)
        self.assertEqual(r.status_code, 200)
        data = {"version": r.context['version']}
        if expected:
            data['estado']=expected
        return u, data

    def test_sin_catalogo_y_configuracion_repetida(self):
        self.kind.delete()
        u = path('configurar_quincenal')
        self.assertContains(self.client.get(self.new), "Configurar pago quincenal")
        self.assertEqual(self.client.get(u).status_code, 405)
        self.assertFalse(TipoNomina.objects.exists())
        self.assertEqual(self.client.post(u, {"empresa_id": 4}).status_code, 400)
        for _ in range(2):
            self.assertRedirects(self.client.post(u), self.new)
        self.assertEqual(TipoNomina.objects.filter(empresa=self.company, periodicidad="QUINCENAL").count(), 1)
        r = self.client.get(self.new)
        self.assertContains(r, "Salario mensual")
        self.assertNotContains(r, "TipoNomina object")
        self.assertFalse(PeriodoNomina.objects.exists())
        self.assertFalse(Nomina.objects.exists())

    def test_error_calendario_seleccion_y_dos_quincenas(self):
        pk = self.kind.pk
        data = valores(self.kind, empleados=[self.worker.pk], corte_novedades='2028-02-20')
        r = self.client.post(self.new, data)
        self.assertEqual(r.status_code, 200)
        self.assertIn('corte_novedades', r.context["form"].errors)
        self.assertContains(r, f'value="{pk}" selected')
        self.assertContains(r, 'value="2028-02-20"')
        self.assertFalse(PeriodoNomina.objects.exists())
        data.update(corte_novedades='2028-02-14', fecha_pago_prevista="2028-02-17")
        self.assertEqual(self.client.post(self.new, data).status_code, 302)
        p = PeriodoNomina.objects.get()
        for _ in range(2):
            self.assertContains(self.client.get(path("periodo", p.pk)), "Sin crear")
        self.assertFalse(Nomina.objects.exists())
        url = path("periodo_editar", p.pk)
        old = self.client.get(url)
        self.assertContains(old, 'value="2028-02-17"')
        self.assertContains(old, 'value="2028-02-14"')
        self.assertNotContains(old, 'name="fecha_pago_efectiva"')
        data.update(fecha_pago_prevista="2028-02-18")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        p.refresh_from_db()
        self.assertEqual((p.fecha_pago_prevista, p.fecha_pago_efectiva, p.tipo_id), (date(2028, 2, 18), None, pk))
        self.assertEqual(self.client.post(self.new, valores(self.kind, 2, empleados=[self.worker.pk])).status_code, 302)
        self.assertEqual(self.client.post(self.new, data).status_code, 200)
        self.assertEqual(PeriodoNomina.objects.count(), 2)
        self.assertContains(self.client.get(path("dashboard")), "Gestionar período")
        self.assertContains(self.client.get(path("dashboard")), "Segunda quincena")
        self.assertFalse(Nomina.objects.exists())

    def test_pr2_02_recalculo_invalida_aprobacion(self):
        from .models import ConceptoNomina, NovedadNomina

        self.client.post(self.new, valores(self.kind, empleados=[self.worker.pk]))
        p = PeriodoNomina.objects.get()
        self.assertEqual(self.client.post(*self.step(p, "calcular")).status_code, 302)
        n = Nomina.objects.get()
        original = n.detalles.get()
        url, anterior = self.step(p, "aprobar", "APROBADA")
        bono = ConceptoNomina.objects.create(
            empresa=self.company, codigo="BONO", nombre="Bono", tipo="INGRESO",
        )
        NovedadNomina.objects.create(empresa=self.company, empleado=self.worker, periodo=p,
                                    concepto=bono, monto=1000, estado="APROBADA")
        self.assertEqual(self.client.post(*self.step(p, "calcular")).status_code, 302)
        nuevo = n.detalles.get()
        self.assertEqual(original.pk, nuevo.pk)
        self.assertEqual(nuevo.ingresos - original.ingresos, 1000)
        self.assertEqual(self.client.post(url, anterior).status_code, 409)
        directa = path("estado", n.pk)
        self.assertEqual(self.client.post(directa, anterior).status_code, 409)
        self.assertEqual(self.client.post(directa, {"estado": "APROBADA"}).status_code, 409)
        versiones = {"estado": "APROBADA", "version": [anterior["version"], anterior["version"]]}
        self.assertEqual(self.client.post(directa, versiones).status_code, 409)
        n.refresh_from_db()
        self.assertEqual(n.estado, "CALCULADA")
        _, actual = self.step(p, "aprobar", "APROBADA")
        self.assertNotEqual(actual["version"], anterior["version"])
        self.assertEqual(self.client.post(url, actual).status_code, 302)
        self.assertEqual(self.client.post(url, actual).status_code, 409)
        n.refresh_from_db()
        self.assertEqual(n.estado, "APROBADA")

    def test_transiciones_confirmadas_no_pagan(self):
        data = valores(self.kind, empleados=[self.worker.pk])
        self.assertEqual(self.client.post(self.new, data).status_code, 302)
        p = PeriodoNomina.objects.get()
        u, args=self.step(p, 'borrador')
        self.assertFalse(Nomina.objects.exists())
        self.assertEqual(self.client.post(u, args).status_code, 302)
        self.assertEqual(self.client.post(u, args).status_code, 409)
        b = Nomina.objects.get()
        self.assertEqual(b.estado, "BORRADOR")
        self.assertEqual(b.detalles.count(), 0)
        self.assertEqual(self.client.post(path('estado', b.pk), {'estado': 'PAGADA'}).status_code, 400)
        self.assertEqual(self.client.get(path('periodo_editar', p.pk)).status_code, 200)
        u, args=self.step(p, 'calcular')
        self.assertEqual(self.client.post(u, args).status_code, 302)
        b.refresh_from_db()
        self.assertEqual((b.estado, b.detalles.get().salario_periodo), ("CALCULADA", Decimal("15000.01")))
        self.assertEqual(self.client.post(u, args).status_code, 409)
        self.assertContains(self.client.get(path("detalle", b.pk)), "Aprobar nómina")
        self.assertEqual(self.client.post(path('periodo_editar', p.pk), data).status_code, 409)
        u, args=self.step(p, "aprobar", "APROBADA")
        self.assertEqual(self.client.post(u, dict(args, estado="CERRADA")).status_code, 400)
        self.assertFalse(ObligacionPagoNomina.objects.exists())
        self.assertEqual(self.client.post(u, args).status_code, 302)
        self.assertEqual(self.client.post(u, args).status_code, 409)
        self.assertEqual(self.client.post(path('calcular', p.pk)).status_code, 409)
        self.assertFalse(PagoNomina.objects.exists())
        u, args=self.step(p, 'cerrar', 'CERRADA')
        self.assertEqual(self.client.post(u, args).status_code, 302)
        self.assertEqual(self.client.post(u, args).status_code, 409)
        b.refresh_from_db()
        self.assertEqual(b.estado, "CERRADA")
        self.assertEqual(HistorialNomina.objects.filter(nomina=b).count(), 2)
        self.assertFalse(PagoNomina.objects.exists())

    def test_frecuencia_y_datos_inyectados(self):
        for code in ('SEMANAL', 'MENSUAL', 'LIBRE'):
            k = TipoNomina.objects.create(empresa=self.company, periodicidad=code, nombre=code)
            self.assertNotContains(self.client.get(self.new), f'value="{k.pk}" selected')
            self.assertEqual(self.client.post(self.new, valores(k)).status_code, 200)
        for changes in (dict(quincena=["2", "1"]), dict(ciclo='2028-02-02'), dict(fecha_pago_efectiva='2028-02-15'), dict(quincena=3),
                        dict(estado='PAGADA'), dict(corte_novedades='2028-02-29'), dict(hasta='2028-02-30'),
                        dict(empresa=99), dict(fecha_pago_prevista='2028-01-01'), dict(quincena="")):
            self.assertEqual(self.client.post(self.new, valores(self.kind, **changes)).status_code, 200)
        self.assertFalse(PeriodoNomina.objects.exists())


    def test_aislamiento_acceso_directo_y_usuario_operativo(self):
        from conduces.models import Empresa
        from django.contrib.auth.models import Permission
        rogue = User.objects.create_superuser("muestra-otra", password="sintetico")
        other = Empresa.objects.create(usuario=rogue, nombre="Empresa de contraste", rnc="101324788", modulo_nomina=True)
        k = TipoNomina.objects.create(empresa=other, nombre="Tipo ajeno", periodicidad="QUINCENAL")
        self.assertNotContains(self.client.get(self.new), "Tipo ajeno")
        self.assertEqual(self.client.post(self.new, valores(k)).status_code, 200)
        self.assertFalse(PeriodoNomina.objects.exists())
        p = self.period(date(2028, 2, 1), 1)
        target = path('periodo', p.pk)
        self.client.force_login(rogue)
        for page in (target, path('periodo_editar', p.pk), path('accion_periodo', p.pk, 'borrador')):
            self.assertEqual(self.client.get(page).status_code, 404)
            self.assertEqual(self.client.post(page, valores(self.kind)).status_code, 404)
        self.assertEqual(self.client.post(path('calcular', p.pk)).status_code, 404)
        self.user.is_superuser = False
        self.user.is_staff = False
        self.user.save()
        self.user.user_permissions.set(Permission.objects.filter(
            content_type__app_label = "nomina", codename="view_nomina"))
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(target), 'Editar calendario')
        self.assertNotContains(self.client.get(path('dashboard')), self.new)
        self.assertEqual(self.client.post(path('accion_periodo', p.pk, 'calcular')).status_code, 403)
        for u0 in (self.new, path("periodo_editar", p.pk), path('configurar_quincenal'), path("calcular", p.pk)):
            self.assertEqual(self.client.post(u0, {}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(target).status_code, 302)
        self.assertFalse(Nomina.objects.exists())

    period = seed.MonthlyBiweeklyPayrollTests.period

    def test_febrero_ciclo_cambiado_y_datos_validos_tras_error(self):
        link = path("configurar_quincenal")
        bad = self.client.post(self.new, valores(self.kind, quincena='2', hasta='2028-02-28', desde='2028-02-16'))
        self.assertIn("hasta", bad.context["form"].errors)
        self.assertFalse(PeriodoNomina.objects.exists())
        self.client.post(link)
        self.assertEqual(TipoNomina.objects.count(), 1)
        self.client.post(self.new, valores(self.kind, empleados=[self.worker.pk]))
        period = PeriodoNomina.objects.get()
        edit = path("periodo_editar", period.pk)
        cal, request=self.step(period, "calcular")
        alt = TipoNomina.objects.create(empresa=self.company, nombre='Otra', periodicidad='QUINCENAL')
        self.assertEqual(self.client.post(edit, valores(alt)).status_code, 200)
        period.refresh_from_db()
        self.assertEqual(period.tipo, self.kind)
        self.assertEqual(self.client.post(edit, valores(self.kind, empleados=[self.worker.pk], fecha_pago_prevista='2028-02-16')).status_code, 302)
        self.assertEqual(self.client.post(cal, request).status_code, 409)
        self.assertFalse(Nomina.objects.exists())
        self.assertFalse(PagoNomina.objects.exists())

    def test_bloquear_referencias_cruzadas_y_estado_duplicado(self):
        from conduces.models import Empresa

        other = Empresa.objects.create(
            usuario = User.objects.create_user("contraste"), nombre="Contraste", rnc="101324788",
            modulo_nomina = True,
        )
        p = self.period(date(2028, 2, 1), 1)
        url, body  =  self.step(p, "borrador")
        self.assertEqual(self.client.post(url, dict(body, estado=["PAGADA", ""])).status_code, 400)
        self.assertEqual(self.client.post(url, dict(body, version=["1", body["version"]])).status_code, 409)
        self.assertFalse(Nomina.objects.exists())
        p.empleados.add(self.worker)
        type(self.worker).objects.filter(pk=self.worker.pk).update(empresa=other)
        self.assertEqual(self.client.get(path("periodo", p.pk)).status_code, 404)
        self.assertEqual(self.client.post(path("calcular", p.pk)).status_code, 404)
        self.assertFalse(Nomina.objects.exists())

    def test_calendario_cerrado_protegido(self):
        p = self.period(date(2028, 2, 1), 1)
        p.estado = "CERRADO"
        p.save()
        for name in ("periodo_editar", "calcular"):
            self.assertEqual(self.client.post(path(name, p.pk), {}).status_code, 409)
        self.assertNotContains(self.client.get(path("periodo", p.pk)), "Editar calendario y empleados")
        self.assertFalse(Nomina.objects.exists())


class Legajo(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed.MonthlyBiweeklyPayrollTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.user)

    def datos(self):
        return dict(nombres='Eva', apellidos='Ensayo', identificacion='LAB-CIVIL', puesto=self.position.pk,
            departamento = self.department.pk, centro=self.center.pk, fecha_ingreso="2026-07-01", salario="32000",
            frecuencia_salario = "MENSUAL", frecuencia_pago="QUINCENAL", forma_pago="TRANSFERENCIA", estado="ACTIVO")

    def test_alta_cambio_y_lectura_de_cada_opcion(self):
        from rrhh.models import Empleado
        new = reverse('rrhh:empleado_crear')
        payload = self.datos()
        self.assertContains(self.client.get(new), '<select name="estado_civil"')
        for phase, x in enumerate(("SOLTERO", "CASADO", "UNION_LIBRE")):
            payload.update(identificacion="LAB-"+x, estado_civil=x)
            r = self.client.post(new, payload)
            self.assertEqual(r.status_code, 302, r.context['form'].errors.as_data() if r.status_code == 200 else "")
            e = Empleado.objects.get(empresa=self.company, identificacion="LAB-"+x)
            self.assertEqual((e.estado_civil, e.frecuencia_salario, e.frecuencia_pago), (x, "MENSUAL", "QUINCENAL"))
            link = reverse("rrhh:empleado_editar", args=[e.pk])
            self.assertContains(self.client.get(link), f'value="{x}" selected')
            newvalue = ("CASADO", "UNION_LIBRE", "SOLTERO")[phase]
            self.assertEqual(self.client.post(link, dict(payload, estado_civil=newvalue)).status_code, 302)
            e.refresh_from_db()
            self.assertEqual(e.estado_civil, newvalue)
            self.assertContains(self.client.get(link), f'value="{newvalue}" selected')
            self.assertContains(self.client.get(link), 'value="2026-07-01"')
            self.assertEqual(self.client.post(link, dict(payload, estado_civil="INVENTADO")).status_code, 200)
            e.refresh_from_db()
            self.assertEqual(e.estado_civil, newvalue)

    def test_historicos_quedan_vacios_o_con_su_texto(self):
        from rrhh.models import Empleado
        from rrhh.forms import EmpleadoForm
        for n, value in enumerate(("", "Viuda", "Casada civil")):
            data = self.datos()
            data["identificacion"]=f"LEG-{n}"
            obj = Empleado.objects.create(empresa=self.company, salario=32000, codigo=f"QA-{n}", estado_civil=value,
                nombres = "Legado", apellidos="Prueba", identificacion=data['identificacion'], fecha_ingreso=date(2026, 7, 1),
                departamento = self.department, centro=self.center, puesto=self.position)
            f = EmpleadoForm(data, empresa=self.company, instance=obj)
            self.assertTrue(f.is_valid(), f.errors.as_data())
            f.save()
            obj.refresh_from_db()
            self.assertEqual(obj.estado_civil, value)
            self.assertEqual(EmpleadoForm(instance=obj, empresa=self.company)['estado_civil'].value(), value)


class PagosWeb(TestCase):
    @classmethod
    def setUpTestData(cls):
        ledger.PayrollPaymentsAccountingTests.setUpTestData.__func__(cls)
    def setUp(self):
        self.client.force_login(self.user)

    def test_pago_no_acepta_estado_ni_saldo_ni_empresa_ajena(self):
        from conduces.models import Empresa

        self.context = OperationContext(empresa=self.company, usuario=self.user, origen="test")
        due = ledger.PayrollPaymentsAccountingTests.obligation(self)
        url = path("pago_crear", due.pk)
        first = self.client.get(url)
        data = dict(fecha="2026-12-18", monto=3000, metodo="TRANSFERENCIA", cuenta=self.bank.pk,
                    clave_idempotencia = first.context["form"]["clave_idempotencia"].value())
        self.assertContains(self.client.post(url, dict(data, monto=[100, 3000])), "instrucciones de pago repetidas")
        for change in (dict(estado="PAGADA"), dict(saldo_pendiente=0), dict(empresa=999)):
            self.assertContains(self.client.post(url, dict(data, **change)), "no se asignan")
        self.assertEqual(self.client.put(url).status_code, 405)
        rogue = User.objects.create_superuser("ajena", password="prueba-local")
        Empresa.objects.create(usuario=rogue, nombre="Ajena", rnc="101324788", modulo_nomina=True)
        self.client.force_login(rogue)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, data).status_code, 404)
        due.refresh_from_db()
        self.assertEqual(due.saldo_pendiente, 9000)
        self.assertFalse(PagoNomina.objects.exists())

    def test_aplicar_pago_parcial_y_total_con_fecha_efectiva(self):
        self.context = OperationContext(empresa=self.company, usuario=self.user, origen="test")
        due = ledger.PayrollPaymentsAccountingTests.obligation(self)
        path0 = path("pago_crear", due.pk)
        first = self.client.get(path0)
        self.assertContains(first, 'type="date"')
        self.assertContains(first, 'name="referencia"')
        key = first.context['form']['clave_idempotencia'].value()
        dados = {"fecha": "2026-12-20", "monto": "3000", "metodo": "TRANSFERENCIA", "referencia": "LAB-U-31",
               "clave_idempotencia": key, "cuenta": self.bank.pk}
        bad = self.client.post(path0, dict(dados, monto=0))
        self.assertContains(bad, 'value="2026-12-20"')
        self.assertFalse(PagoNomina.objects.exists())
        for _ in range(2):
            self.assertEqual(self.client.post(path0, dados).status_code, 302)
        due.refresh_from_db()
        self.assertEqual((due.saldo_pendiente, PagoNomina.objects.count()), (6000, 1))
        self.assertContains(self.client.get(path('detalle', self.payroll.pk)), 'Registrar pago')
        self.assertEqual(self.client.post(path0, dict(dados, clave_idempotencia=uuid4(), monto=6000,
            referencia = "LAB-U-32", fecha="2026-12-21")).status_code, 302)
        due.refresh_from_db()
        self.assertEqual((due.saldo_pendiente, due.estado), (0, 'PAGADA'))
        self.assertEqual(PagoNomina.objects.count(),2)
        self.assertNotContains(self.client.get(path('detalle',self.payroll.pk)),path0)
