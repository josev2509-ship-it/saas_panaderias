from calendar import monthrange
from datetime import date
from decimal import Decimal
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from conduces.models import Empresa
from rrhh.models import CentroTrabajo, Departamento, Empleado, Puesto

from .deduction_services import (
    finalize_payroll_obligations,
    reverse_payroll_obligations,
    split_monthly,
)
from .documents import regalia_pdf
from .forms import AsignacionConceptoForm
from .loan_services import finalize_payroll_loans, prepare_loan, provision_payroll_loans, reverse_payroll_loans
from .models import (
    AcumuladoInicialRegalia,
    AplicacionObligacionNomina,
    AsignacionConceptoEmpleado,
    ConceptoNomina,
    ConsultaParametroOficial,
    CuotaPrestamoEmpleado,
    ObligacionMensualNomina,
    Nomina,
    ParametroLegalNomina,
    PeriodoNomina,
    PlantillaDocumentoRRHH,
    PrestamoEmpleado,
    PropuestaParametroOficial,
    RegaliaPascual,
    TipoNomina,
)
from .official_parameters import apply_official_update, parse_dgii, parse_tss, search_official_updates
from .parameter_catalog import content_hash, ensure_offline_catalog
from .payroll_engine import calculate_isr_annual, ensure_legal_parameters, process_payroll
from .regalia_services import calculate_regalia


TSS_FIXTURE = """
<html><body>
Seguro de Riesgo Laboral RD$ 92,892.00. Seguro Familiar de Salud RD$ 232,230.00.
Seguro de Vejez, Discapacidad y Sobrevivencia RD$ 464,460.00.
Seguro Familiar de Salud Seguro de Vejez, Discapacidad y Sobrevivencia Seguro de Riesgos Laborales
Trabajador 3.04% 2.87% No se le retienen aportes. Empleador 7.09% 7.10%
1% cuota fija más un porciento variante de 0.10-0.30 dependiendo el factor de riesgo.
</body></html>
""".encode("utf-8")

DGII_FIXTURE = """
<html><body>Escala retención asalariados 2026
Rentas hasta RD$416,220.01 Exento.
Rentas desde RD$416,220.01 hasta RD$624,329.01 15% del excedente de RD$416,220.01.
Rentas desde RD$624,329.01 hasta RD$867,123.00 RD$31,216.00 más el 20% del excedente de RD$624,329.01.
Rentas desde RD$867,123.01 en adelante RD$79,776.00 más el 25% del excedente de RD$867,123.01.
</body></html>
""".encode("utf-8")


class Payroll07BTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser("nomina-07b", "07b@example.test", "test")
        cls.company = Empresa.objects.create(
            usuario=cls.user, nombre="Nómina 07-B", rnc="101077001", modulo_nomina=True
        )
        cls.department = Departamento.objects.create(empresa=cls.company, codigo="ADM", nombre="Administración")
        cls.position = Puesto.objects.create(empresa=cls.company, codigo="ANA", nombre="Analista")
        cls.center = CentroTrabajo.objects.create(empresa=cls.company, codigo="SDQ", nombre="Principal")
        cls.biweekly = TipoNomina.objects.create(empresa=cls.company, nombre="Quincenal", periodicidad="QUINCENAL")
        cls.monthly = TipoNomina.objects.create(empresa=cls.company, nombre="Mensual", periodicidad="MENSUAL")
        ensure_legal_parameters(cls.company, date(2026, 8, 31))

    def setUp(self):
        self.client.force_login(self.user)

    def employee(self, code="EMP", salary="30000.00"):
        return Empleado.objects.create(
            empresa=self.company,
            codigo=code,
            nombres="Persona",
            apellidos=code,
            identificacion=f"ID-{code}",
            puesto=self.position,
            departamento=self.department,
            centro=self.center,
            fecha_ingreso=date(2020, 1, 1),
            salario=Decimal(salary),
            frecuencia_salario="MENSUAL",
            frecuencia_pago="QUINCENAL",
            estado="ACTIVO",
        )

    def fortnight(self, month, number, employee, *, nature="ORDINARIA"):
        cycle = date(2026, month, 1)
        end = 15 if number == 1 else monthrange(2026, month)[1]
        start = 1 if number == 1 else 16
        period = PeriodoNomina.objects.create(
            empresa=self.company,
            tipo=self.biweekly,
            desde=date(2026, month, start),
            hasta=date(2026, month, end),
            ciclo=cycle,
            quincena=number,
            corte_novedades=date(2026, month, end),
            fecha_pago_prevista=date(2026, month, end),
            calendario_version="SINTETICO-07B",
            naturaleza=nature,
        )
        period.empleados.set([employee])
        return period

    def month_period(self, month, employee, *, nature="ORDINARIA"):
        period = PeriodoNomina.objects.create(
            empresa=self.company,
            tipo=self.monthly,
            desde=date(2026, month, 1),
            hasta=date(2026, month, monthrange(2026, month)[1]),
            ciclo=date(2026, month, 1),
            naturaleza=nature,
        )
        period.empleados.set([employee])
        return period

    def test_split_monthly_preserves_cents_and_three_modes(self):
        self.assertEqual(split_monthly("100.01", "AMBAS"), (Decimal("50.01"), Decimal("50.00")))
        self.assertEqual(split_monthly("1500", "Q1"), (Decimal("1500.00"), Decimal("0.00")))
        self.assertEqual(split_monthly("1500", "Q2"), (Decimal("0.00"), Decimal("1500.00")))

    def test_configured_discount_has_one_obligation_and_q2_can_run_first(self):
        employee = self.employee("INVERSE")
        concept = ConceptoNomina.objects.create(
            empresa=self.company, codigo="COOP", nombre="Aporte autorizado", tipo="DEDUCCION",
            metodo_calculo="FIJO", unidad="MENSUAL",
        )
        assignment = AsignacionConceptoEmpleado.objects.create(
            empresa=self.company, empleado=employee, concepto=concept,
            metodo_calculo="FIJO", base_calculo="IMPORTE_EXPLICITO", unidad="MENSUAL",
            distribucion="AMBAS", importe=Decimal("100.01"), vigente_desde=date(2026, 8, 1),
        )
        q1, q2 = self.fortnight(8, 1, employee), self.fortnight(8, 2, employee)
        second = process_payroll(empresa=self.company, periodo=q2).detalles.get()
        first = process_payroll(empresa=self.company, periodo=q1).detalles.get()
        obligation = ObligacionMensualNomina.objects.get(asignacion=assignment)
        self.assertEqual((obligation.programado_q1, obligation.programado_q2), (Decimal("50.01"), Decimal("50.00")))
        self.assertEqual(first.lineas.get(concepto=concept).monto, Decimal("50.01"))
        self.assertEqual(second.lineas.get(concepto=concept).monto, Decimal("50.00"))
        process_payroll(empresa=self.company, periodo=q1)
        self.assertEqual(obligation.aplicaciones.count(), 2)

    def test_percentage_assignment_uses_identified_monthly_salary_base(self):
        employee = self.employee("PERCENT", "30000")
        concept = ConceptoNomina.objects.create(empresa=self.company, codigo="CINCO", nombre="Cinco", tipo="DEDUCCION")
        AsignacionConceptoEmpleado.objects.create(
            empresa=self.company, empleado=employee, concepto=concept,
            metodo_calculo="PORCENTAJE", base_calculo="SALARIO_MENSUAL", tasa=Decimal("0.05"),
            unidad="MENSUAL", distribucion="AMBAS", vigente_desde=date(2026, 9, 1),
        )
        first = process_payroll(empresa=self.company, periodo=self.fortnight(9, 1, employee)).detalles.get()
        self.assertEqual(first.lineas.get(concepto=concept).monto, Decimal("750.00"))

    def test_legal_obligations_are_monthly_and_isr_is_not_exempted_twice(self):
        employee = self.employee("LEGAL", "40000")
        first = process_payroll(empresa=self.company, periodo=self.fortnight(10, 1, employee)).detalles.get()
        second = process_payroll(empresa=self.company, periodo=self.fortnight(10, 2, employee)).detalles.get()
        self.assertEqual(first.afp_empleado + second.afp_empleado, Decimal("1148.00"))
        self.assertEqual(first.sfs_empleado + second.sfs_empleado, Decimal("1216.00"))
        self.assertEqual(first.isr + second.isr, Decimal("442.65"))
        self.assertEqual((first.isr, second.isr), (Decimal("221.33"), Decimal("221.32")))

    def test_finalize_and_reverse_obligation_are_idempotent(self):
        employee = self.employee("REV")
        payroll = process_payroll(empresa=self.company, periodo=self.fortnight(11, 1, employee))
        finalize_payroll_obligations(payroll)
        finalize_payroll_obligations(payroll)
        self.assertFalse(AplicacionObligacionNomina.objects.filter(nomina=payroll, estado="PROVISIONAL").exists())
        reverse_payroll_obligations(payroll)
        reverse_payroll_obligations(payroll)
        self.assertTrue(AplicacionObligacionNomina.objects.filter(nomina=payroll, estado="REVERSADA").exists())

    def test_foreign_employee_cannot_be_posted_in_discount_form(self):
        outsider = User.objects.create_user("other-07b")
        other = Empresa.objects.create(usuario=outsider, nombre="Otra 07B", modulo_nomina=True)
        department = Departamento.objects.create(empresa=other, codigo="D", nombre="D")
        position = Puesto.objects.create(empresa=other, codigo="P", nombre="P")
        center = CentroTrabajo.objects.create(empresa=other, codigo="C", nombre="C")
        foreign = Empleado.objects.create(
            empresa=other, codigo="F", nombres="Fuera", apellidos="Tenant", identificacion="F-07B",
            puesto=position, departamento=department, centro=center, fecha_ingreso=date(2020, 1, 1),
            salario=30000, frecuencia_pago="QUINCENAL",
        )
        concept = ConceptoNomina.objects.create(empresa=self.company, codigo="LOCAL", nombre="Local", tipo="DEDUCCION")
        form = AsignacionConceptoForm(empresa=self.company, data={
            "empleado": foreign.pk, "concepto": concept.pk, "metodo_calculo": "FIJO",
            "base_calculo": "IMPORTE_EXPLICITO", "unidad": "MENSUAL", "distribucion": "AMBAS",
            "importe": "100", "vigente_desde": "2026-08-01", "prioridad": 100, "activo": True,
        })
        self.assertFalse(form.is_valid())
        self.assertIn("empleado", form.errors)

    def test_loan_last_installment_is_remainder_and_extraordinary_skips_it(self):
        employee = self.employee("LOAN")
        loan = PrestamoEmpleado(
            empresa=self.company, empleado=employee, principal=Decimal("100"), saldo=0,
            cuotas=3, monto_cuota=0, estado="ACTIVO",
        )
        prepare_loan(loan, usuario=self.user)
        amounts = []
        for month in (1, 2, 3):
            payroll = process_payroll(empresa=self.company, periodo=self.month_period(month, employee))
            quota = CuotaPrestamoEmpleado.objects.get(prestamo=loan, nomina=payroll)
            amounts.append(quota.monto)
            finalize_payroll_loans(payroll)
        loan.refresh_from_db()
        self.assertEqual(amounts, [Decimal("33.33"), Decimal("33.33"), Decimal("33.34")])
        self.assertEqual((loan.saldo, loan.estado), (Decimal("0.00"), "PAGADO"))
        reverse_payroll_loans(payroll)
        reverse_payroll_loans(payroll)
        loan.refresh_from_db()
        self.assertEqual((loan.saldo, loan.estado), (Decimal("33.34"), "ACTIVO"))
        extraordinary = process_payroll(
            empresa=self.company, periodo=self.month_period(4, employee, nature="EXTRAORDINARIA")
        )
        self.assertFalse(CuotaPrestamoEmpleado.objects.filter(nomina=extraordinary).exists())

    def test_same_loan_period_is_not_reserved_by_a_second_batch_or_reactivated(self):
        employee = self.employee("LOAN-KEY")
        loan = PrestamoEmpleado(
            empresa=self.company, empleado=employee, principal=Decimal("90"), saldo=0,
            cuotas=3, monto_cuota=0, estado="ACTIVO",
        )
        prepare_loan(loan, usuario=self.user)
        first_period = self.fortnight(5, 1, employee)
        other_kind = TipoNomina.objects.create(empresa=self.company, nombre="Segundo lote", periodicidad="QUINCENAL")
        second_period = PeriodoNomina.objects.create(
            empresa=self.company, tipo=other_kind, desde=first_period.desde, hasta=first_period.hasta,
            ciclo=first_period.ciclo, quincena=1, corte_novedades=first_period.hasta,
            fecha_pago_prevista=first_period.hasta, calendario_version="SINTETICO-07B",
        )
        first_payroll = Nomina.objects.create(empresa=self.company, periodo=first_period, numero="NOM-LOAN-A")
        second_payroll = Nomina.objects.create(empresa=self.company, periodo=second_period, numero="NOM-LOAN-B")
        first_total, _ = provision_payroll_loans(payroll=first_payroll, employee=employee)
        second_total, _ = provision_payroll_loans(payroll=second_payroll, employee=employee)
        self.assertEqual((first_total, second_total), (Decimal("30.00"), Decimal("0.00")))
        finalize_payroll_loans(first_payroll)
        reverse_payroll_loans(first_payroll)
        retried_total, _ = provision_payroll_loans(payroll=first_payroll, employee=employee)
        self.assertEqual(retried_total, Decimal("0.00"))

    def test_offline_catalog_is_idempotent_and_preserves_january_february(self):
        before = ParametroLegalNomina.objects.filter(empresa=self.company).count()
        ensure_offline_catalog(self.company)
        ensure_offline_catalog(self.company)
        self.assertEqual(ParametroLegalNomina.objects.filter(empresa=self.company).count(), before)
        january = ensure_legal_parameters(self.company, date(2026, 1, 15))
        february = ensure_legal_parameters(self.company, date(2026, 2, 15))
        self.assertEqual(january.tope_sfs, Decimal("216748.00"))
        self.assertEqual(february.tope_sfs, Decimal("232230.00"))
        with self.assertRaises(ValidationError):
            ensure_legal_parameters(self.company, date(2027, 1, 1))

    def test_manual_parameter_closes_previous_validity_without_touching_templates(self):
        current = ensure_legal_parameters(self.company, date(2026, 2, 15))
        response = self.client.post(reverse("nomina:parametro_manual"), data={
            "nombre": "Parámetros manuales documentados · marzo",
            "vigente_desde": "2026-03-01",
            "vigente_hasta": "2026-12-31",
            "jurisdiccion": "DO",
            "regimen": "CONTRIBUTIVO_ORDINARIO",
            "sfs_empleado": "0.030400",
            "afp_empleado": "0.028700",
            "sfs_empleador": "0.070900",
            "svds_empleador": "0.071000",
            "srl_fijo": "0.010000",
            "srl_variable": "0.000000",
            "infotep_empleador": "0.010000",
            "tope_sfs": "232230.00",
            "tope_svds": "464460.00",
            "tope_srl": "92892.00",
            "escala_isr": json.dumps(current.escala_isr),
            "instrumento": "Documento manual sintético",
            "articulo": "Prueba focal",
            "fuente_url": "https://example.test/parametro-manual",
            "publicado_en": "2026-02-20",
            "motivo": "Prueba de vigencia histórica",
            "activo": True,
        })
        self.assertEqual(response.status_code, 302)
        current.refresh_from_db()
        created = ParametroLegalNomina.objects.get(
            empresa=self.company, nombre="Parámetros manuales documentados · marzo"
        )
        self.assertEqual(current.vigente_hasta, date(2026, 2, 28))
        self.assertEqual(created.version, current.version + 1)
        self.assertEqual(created.procedencia, "MANUAL")

        template_response = self.client.post(reverse("nomina:plantilla_crear"), data={
            "tipo": "NOMINA",
            "encabezado": "Plantilla sintética",
            "firmante": "Responsable",
            "cargo_firmante": "RRHH",
            "pie": "Pie",
            "cuerpo": "Contenido",
            "activo": True,
        })
        self.assertEqual(template_response.status_code, 302)
        self.assertTrue(PlantillaDocumentoRRHH.objects.filter(
            empresa=self.company, tipo="NOMINA", encabezado="Plantilla sintética"
        ).exists())

    def test_official_adapters_require_complete_recognized_tables(self):
        self.assertEqual(parse_tss(TSS_FIXTURE)["payload"]["tope_sfs"], "232230.00")
        dgii = parse_dgii(DGII_FIXTURE)
        self.assertEqual(len(dgii["payload"]["escala_isr"]), 4)
        self.assertTrue(dgii["requiere_revision"])
        self.assertEqual(dgii["payload"]["escala_isr"][0]["hasta"], "416220.00")
        self.assertEqual(dgii["payload"]["escala_isr"][1]["hasta"], "624329.00")
        with self.assertRaises(ValidationError):
            parse_tss(b"<html>92,892.00</html>")

    def test_dgii_boundaries_do_not_overlap_or_create_a_cent_gap(self):
        scale = parse_dgii(DGII_FIXTURE)["payload"]["escala_isr"]
        self.assertEqual(calculate_isr_annual(Decimal("416220.00"), scale), Decimal("0.00"))
        self.assertEqual(calculate_isr_annual(Decimal("416220.01"), scale), Decimal("0.00"))
        self.assertEqual(calculate_isr_annual(Decimal("416220.02"), scale), Decimal("0.00"))
        self.assertEqual(calculate_isr_annual(Decimal("624329.00"), scale), Decimal("31216.35"))
        self.assertEqual(calculate_isr_annual(Decimal("624329.01"), scale), Decimal("31216.00"))

    @patch("nomina.official_parameters.timezone.localdate", return_value=date(2026, 12, 21))
    def test_successful_official_check_without_changes_is_recorded(self, _localdate):
        def fetcher(url):
            return TSS_FIXTURE if "tss" in url else DGII_FIXTURE
        consultation = search_official_updates(empresa=self.company, usuario=self.user, fetcher=fetcher)
        self.assertEqual(consultation.estado, "OK")
        self.assertEqual(
            set(consultation.propuestas.values_list("estado", flat=True)),
            {"SIN_CAMBIOS", "CONFLICTO"},
        )
        self.assertIn(".01", consultation.propuestas.get(fuente="DGII").mensaje)

    @patch("nomina.official_parameters.timezone.localdate", return_value=date(2026, 12, 21))
    def test_official_update_creates_one_version_and_repeated_apply_is_idempotent(self, _localdate):
        current = ensure_legal_parameters(self.company, date(2026, 12, 21))
        consultation = ConsultaParametroOficial.objects.create(
            empresa=self.company, iniciada_por=self.user, estado="OK", version_base=current.version
        )
        proposal = PropuestaParametroOficial.objects.create(
            consulta=consultation, fuente="TSS", documento="Documento de prueba institucional",
            fuente_url="https://www.tss.gob.do/preguntas-frecuentes/", vigente_desde=date(2026, 12, 22),
            payload={"tope_sfs": "233000.00"}, contenido_hash=content_hash({"tope_sfs": "233000.00"}),
            evidencia_hash="a" * 64, estado="PENDIENTE",
        )
        applied = apply_official_update(empresa=self.company, consultation=consultation, usuario=self.user)
        again = apply_official_update(empresa=self.company, consultation=consultation, usuario=self.user)
        self.assertEqual(applied.pk, again.pk)
        self.assertEqual(applied.tope_sfs, Decimal("233000.00"))
        proposal.refresh_from_db()
        self.assertEqual(proposal.parametro_aplicado_id, applied.pk)

    def test_regalia_examples_persist_sources_and_document_without_marking_paid(self):
        cases = (("FULL", "360000.00", "30000.00"), ("HALF", "180000.00", "15000.00"), ("RAISE", "396000.00", "33000.00"), ("CENTS", "360000.12", "30000.01"))
        for index, (code, accumulated, expected) in enumerate(cases, start=1):
            employee = self.employee(code)
            AcumuladoInicialRegalia.objects.create(
                empresa=self.company, empleado=employee, anio=2026,
                cobertura_desde=date(2026, 1, 1), cobertura_hasta=date(2026, 12, 31),
                importe_elegible=Decimal(accumulated), descripcion_fuente=f"Histórico sintético {index}",
                creado_por=self.user,
            )
            item = calculate_regalia(empresa=self.company, employee=employee, year=2026)
            item.refresh_from_db()
            self.assertEqual(item.duodecima, Decimal(expected))
            self.assertEqual(item.estado, "CALCULADA")
            self.assertEqual(item.total_pagado, Decimal("0.00"))
            self.assertEqual(item.fuentes_detalle.count(), 1)
            self.assertTrue(regalia_pdf(item).startswith(b"%PDF"))

    def test_regalia_rejects_overlap_and_cross_tenant_access(self):
        employee = self.employee("OVERLAP")
        payroll = process_payroll(empresa=self.company, periodo=self.month_period(6, employee))
        payroll.estado = "CERRADA"
        payroll.save(update_fields=("estado",))
        AcumuladoInicialRegalia.objects.create(
            empresa=self.company, empleado=employee, anio=2026,
            cobertura_desde=date(2026, 6, 1), cobertura_hasta=date(2026, 6, 30),
            importe_elegible=30000, descripcion_fuente="Duplicado intencional", creado_por=self.user,
        )
        with self.assertRaisesMessage(ValidationError, "solapa"):
            calculate_regalia(empresa=self.company, employee=employee, year=2026)
        safe = self.employee("SAFE")
        AcumuladoInicialRegalia.objects.create(
            empresa=self.company, empleado=safe, anio=2026,
            cobertura_desde=date(2026, 1, 1), cobertura_hasta=date(2026, 5, 31),
            importe_elegible=150000, descripcion_fuente="Histórico", creado_por=self.user,
        )
        item = calculate_regalia(empresa=self.company, employee=safe, year=2026)
        outsider = User.objects.create_superuser("outsider-07b", "outside@example.test", "test")
        Empresa.objects.create(usuario=outsider, nombre="Tenant afuera", modulo_nomina=True)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse("nomina:regalia_detalle", args=[item.pk])).status_code, 404)

    def test_regalia_projection_requires_review_and_approval_does_not_pay(self):
        employee = self.employee("PROJECT")
        AcumuladoInicialRegalia.objects.create(
            empresa=self.company, empleado=employee, anio=2026,
            cobertura_desde=date(2026, 1, 1), cobertura_hasta=date(2026, 11, 30),
            importe_elegible=330000, descripcion_fuente="Enero a noviembre", creado_por=self.user,
        )
        item = calculate_regalia(
            empresa=self.company, employee=employee, year=2026, project_december=True
        )
        self.assertTrue(item.requiere_revision)
        self.assertEqual(self.client.post(reverse("nomina:regalia_aprobar", args=[item.pk])).status_code, 409)
        item = calculate_regalia(empresa=self.company, employee=employee, year=2026, project_december=False)
        response = self.client.post(reverse("nomina:regalia_aprobar", args=[item.pk]))
        self.assertEqual(response.status_code, 302)
        item.refresh_from_db()
        self.assertEqual((item.estado, item.total_pagado), ("PENDIENTE_PAGO", Decimal("0.00")))
