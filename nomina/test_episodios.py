from datetime import date
from decimal import Decimal as D

from django.core.exceptions import ValidationError
from django.test import TestCase

from core.application.operation_context import OperationContext
from rrhh.models import ContratoEmpleado, ReingresoEmpleado, SalidaEmpleado

from . import test_monthly_biweekly as seed
from .deduction_services import finalize_payroll_obligations
from .episodios import habilitar_reingreso
from .models import ConceptoNomina, ParametroLegalNomina, NovedadNomina, ObligacionPagoNomina, PoliticaReingreso
from .payment_services import ensure_payroll_obligation
from .payroll_engine import process_payroll


class Vigencias(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed.MonthlyBiweeklyPayrollTests.setUpTestData.__func__(cls)
        from catalogos.models import Moneda, MonedaEmpresa
        MonedaEmpresa.objects.create(empresa=cls.company,moneda=Moneda.objects.create(
            codigo="DOP",nombre="Moneda de prueba",simbolo="RD$"),activa=True,es_base=True)

    employee = seed.MonthlyBiweeklyPayrollTests.employee
    period = seed.MonthlyBiweeklyPayrollTests.period
    pair = seed.MonthlyBiweeklyPayrollTests.pair

    def calcular(self, periodo):
        n = process_payroll(empresa=self.company, periodo=periodo, usuario=self.user)
        self.assertFalse(n.requiere_revision)
        finalize_payroll_obligations(n)
        n.estado="CERRADA"
        n.save()
        return n.detalles.get()

    def reincorporar(self, *, solape=False):
        e=self.employee(salary="30000")
        q1,q2=self.pair(employees=[e])
        ctx=OperationContext(empresa=self.company,usuario=self.user,origen="rrhh.reingreso")
        # Cada expediente tiene su vigencia al firmarse. El cierre pertenece
        # a la salida registrada, no a una edición del documento firmado.
        def contrato(desde, salario, *, version, fin=None):
            return ContratoEmpleado.objects.create(
                empresa=self.company, empleado=e, inicio=desde, fin=fin, puesto=e.puesto,
                tipo="INDEFINIDO", salario=salario, estado="ACTIVO", version=version, firmado=True,
            )

        contrato(e.fecha_ingreso, 30000, version=1, fin=q2.desde if solape else q1.hasta)
        prev=self.calcular(q1)
        frozen=prev.snapshot
        due=ensure_payroll_obligation(context=ctx,detail=prev)
        SalidaEmpleado.objects.create(empleado=e,empresa=self.company,fecha_salida=q1.hasta,
            ultima_fecha_laborada=q1.hasta,estado="CERRADA",responsable="Acta",tipo="RENUNCIA")
        e.fecha_ingreso=q2.desde
        e.salario=D(36000)
        e.save()
        ep=ReingresoEmpleado.objects.create(empleado=e,empresa=self.company,fecha_reingreso=e.fecha_ingreso,
            salario=36000,puesto=e.puesto,centro=e.centro,departamento=e.departamento,tipo_contrato="INDEFINIDO")
        args=dict(context=ctx,episodio=ep,contrato=contrato(q2.desde, 36000, version=2),soporte="Acto de reingreso",continuidad="PENDIENTE")
        return args,q2,due,frozen

    def test_contrato_de_origen_firmado_no_admite_cambio_tras_la_salida(self):
        args, segundo, deuda, _ = self.reincorporar()
        anterior = ContratoEmpleado.objects.exclude(pk=args["contrato"].pk).get()
        self.assertEqual(anterior.fin, deuda.detalle_nomina.nomina.periodo.hasta)
        self.assertEqual(args["contrato"].inicio, segundo.desde)
        self.assertTrue(anterior.firmado)
        anterior.estado = "FINALIZADO"
        with self.assertRaisesMessage(ValueError, "firmado"):
            anterior.save(update_fields=["estado"])
        anterior.refresh_from_db()
        self.assertEqual((anterior.estado, anterior.firmado), ("ACTIVO", True))
        self.assertEqual(anterior.fin, deuda.detalle_nomina.nomina.periodo.hasta)

    def test_dos_contratos_un_ciclo_y_una_identidad(self):
        args,second,due,snap=self.reincorporar()
        pol=habilitar_reingreso(**args)
        self.assertEqual(habilitar_reingreso(**args).pk,pol.pk)
        self.assertEqual(pol.continuidad,"PENDIENTE")
        d=self.calcular(second)
        old=due.detalle_nomina
        old.refresh_from_db()
        self.assertEqual((old.snapshot,old.salario_periodo,d.salario_periodo),(snap,15000,18000))
        self.assertEqual((d.empleado_id,d.snapshot["tramo"]["anterior"]),(old.empleado_id,old.pk))
        self.assertEqual(d.snapshot["bases"]["tss_mensual"],"33000.00")
        self.assertEqual(d.afp_empleado+old.afp_empleado,D("947.10"))
        self.assertEqual(ensure_payroll_obligation(context=args["context"],detail=old).pk,due.pk)
        self.assertEqual(ObligacionPagoNomina.objects.get().saldo_pendiente, old.neto)
        self.assertEqual(old.empleado.referencias_salario_nomina.get().salario_mensual,30000)

    def test_politica_registrada_en_pantalla_y_fuentes_anuales(self):
        from django.urls import reverse
        from .regalia_services import calculate_regalia
        args,second,due,snap=self.reincorporar()
        ep=args["episodio"]
        self.client.force_login(self.user)
        link=reverse("nomina:episodio",args=[ep.pk])
        self.assertContains(self.client.get(link),"Nuevo contrato firmado")
        self.assertRedirects(self.client.post(link,dict(contrato=args["contrato"].pk,
            soporte=args["soporte"],continuidad="PENDIENTE")),link)
        self.assertContains(self.client.get(link),"PENDIENTE")
        self.calcular(second)
        args["episodio"].refresh_from_db()
        anual=calculate_regalia(empresa=self.company,employee=ep.empleado,year=2026)
        self.assertEqual((anual.total_base,anual.duodecima,anual.fuentes_detalle.count()),(33000,2750,2))
        self.assertEqual(calculate_regalia(empresa=self.company,employee=ep.empleado,year=2026).pk,anual.pk)
        self.assertEqual(anual.fuentes_detalle.count(),2)
        self.assertEqual(ObligacionPagoNomina.objects.count(),1)

    def test_no_reabre_regalia_pagada_ni_liquidacion_por_nuevo_tramo(self):
        from .models import RegaliaPascual,LiquidacionLaboral
        from .regalia_services import calculate_regalia
        args,second,due,_=self.reincorporar()
        emp=due.empleado
        closed=LiquidacionLaboral.objects.create(empresa=self.company,empleado=emp,fecha=second.desde,
            fecha_salida=due.detalle_nomina.nomina.periodo.hasta,total=D("7200"),estado="PAGADA")
        annual=calculate_regalia(empresa=self.company,employee=emp,year=2026)
        annual.total_pagado=annual.total_reconocido
        annual.estado="PAGADA"
        annual.save()
        habilitar_reingreso(**args)
        self.calcular(second)
        with self.assertRaises(ValidationError):
            calculate_regalia(empresa=self.company,employee=emp,year=2026)
        annual.refresh_from_db()
        closed.refresh_from_db()
        self.assertEqual((annual.total_pagado,annual.estado,closed.total,closed.estado),(1250,"PAGADA",7200,"PAGADA"))
        self.assertEqual((RegaliaPascual.objects.count(),LiquidacionLaboral.objects.count()),(1,1))
        self.assertEqual(ObligacionPagoNomina.objects.count(),1)

    def test_sin_dictamen_no_infiere_y_bloquea_solape(self):
        args,second,due,snap=self.reincorporar(solape=True)
        with self.assertRaises(ValidationError):
            habilitar_reingreso(**dict(args,continuidad=""))
        old=ContratoEmpleado.objects.exclude(pk=args["contrato"].pk).get()
        self.assertTrue(old.firmado)
        self.assertEqual(old.fin, second.desde)
        with self.assertRaises(ValidationError):
            habilitar_reingreso(**args)
        n=process_payroll(empresa=self.company, periodo=second)
        self.assertTrue(n.requiere_revision)
        self.assertFalse(PoliticaReingreso.objects.exists())

    def test_importe_no_ordinario_aislado_y_vigencia_srl(self):
        from .documents import payroll_pdf
        e=self.employee(salary="40100.03")
        p,q=self.pair(employees=[e])
        c=ConceptoNomina.objects.create(empresa=self.company,codigo="COMISION_DOC",cotiza_tss=True,
            cotiza_infotep=True,nombre="Comisión pactada",tipo="INGRESO",gravable=True)
        NovedadNomina.objects.create(empresa=self.company,concepto=c,empleado=e,periodo=p,monto="99.99")
        a=self.calcular(p)
        b=self.calcular(q)
        self.assertEqual((a.afp_empleado+b.afp_empleado,a.sfs_empleado+b.sfs_empleado),
                         (D("1153.74"),D("1222.08")))
        self.assertEqual(a.srl_empleador+b.srl_empleador,D("402.00"))
        self.assertEqual((a.infotep_empleador+b.infotep_empleador,a.infotep_empleador),(D("402.00"),201))
        self.assertEqual(a.snapshot["bases"]["riesgo"]["variable"],"0.000000")
        self.assertTrue(a.snapshot["bases"]["riesgo"]["advertencia"])
        self.assertTrue(payroll_pdf(a.nomina).startswith(b"%PDF"))

    def test_riesgo_topes_centavos_y_utilidad_en_q2(self):
        e=self.employee(salary="500000.01")
        for month,tope,riesgo in ((1,"86699.20","953.69"),(2,"92892.00","1021.81")):
            q1,q2=self.pair(2026,month,employees=[e])
            legal=ParametroLegalNomina.objects.get(empresa=self.company,vigente_desde=q1.desde)
            legal.srl_variable=D("0.0010")
            legal.save()
            a=self.calcular(q1)
            c,_=ConceptoNomina.objects.get_or_create(empresa=self.company,codigo="UTILIDADES_ART24",
                          defaults=dict(nombre="Participación",tipo="INGRESO",gravable=True))
            NovedadNomina.objects.create(empresa=self.company,concepto=c,empleado=e,periodo=q2,monto="1001.00")
            b=self.calcular(q2)
            self.assertEqual((a.srl_empleador+b.srl_empleador,a.infotep_empleador+b.infotep_empleador),(D(riesgo),D(5000)))
            self.assertEqual(a.srl_empleador,D("476.85" if month==1 else "510.91"))
            self.assertEqual((a.otros_descuentos,b.otros_descuentos),(0,D("5.01")))
            self.assertEqual(b.snapshot["bases"]["riesgo"]["tope"],tope)
            self.assertEqual(b.snapshot["bases"]["tss_mensual"],"500000.01")
            self.assertEqual(b.lineas.get(concepto__codigo="INFOTEP_BENEF").monto,D("5.01"))
            self.assertEqual(a.afp_empleado+b.afp_empleado,D("12441.34" if month==1 else "13330.00"))

    def test_no_clasificar_utilidad_como_salario_tss(self):
        e=self.employee()
        p,_=self.pair(employees=[e])
        c=ConceptoNomina.objects.create(empresa=self.company,codigo="UTILIDADES_ART24",cotiza_tss=True,
                nombre="Datos inconsistentes",tipo="INGRESO",gravable=True)
        NovedadNomina.objects.create(empresa=self.company,concepto=c,empleado=e,periodo=p,monto=500)
        with self.assertRaises(ValidationError):
            process_payroll(empresa=self.company,periodo=p)
