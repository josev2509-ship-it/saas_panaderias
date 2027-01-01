from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from conduces.models import Empresa
from rrhh.models import AusenciaEmpleado, CentroTrabajo, Departamento, Empleado, LicenciaEmpleado, Puesto

from .forms import PeriodoForm
from .models import (
    ConceptoNomina,
    DetalleNominaEmpleado,
    Nomina,
    NovedadNomina,
    PeriodoNomina,
    ParametroLegalNomina,
    ReciboNomina,
    ReferenciaSalarioCiclo,
    TipoNomina,
)
from .payroll_engine import (
    ensure_legal_parameters,
    money,
    process_payroll,
    resumen_ciclo_quincenal,
    salario_ordinario_periodo,
)


class MonthlyBiweeklyPayrollTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser("nomina-qa", "nomina-qa@example.test", "test")
        cls.company = Empresa.objects.create(
            usuario=cls.user, nombre="Nómina QA", rnc="101777001", modulo_nomina=True
        )
        cls.department = Departamento.objects.create(empresa=cls.company, codigo="ADM", nombre="Administración")
        cls.position = Puesto.objects.create(empresa=cls.company, codigo="ANA", nombre="Analista")
        cls.center = CentroTrabajo.objects.create(empresa=cls.company, codigo="SDQ", nombre="Principal")
        cls.kind = TipoNomina.objects.create(empresa=cls.company, nombre="Quincenal ordinaria", periodicidad="QUINCENAL")
        base = ensure_legal_parameters(cls.company, date(2026, 8, 31))
        # Los escenarios de calendario 07-A que cruzan de ejercicio necesitan
        # una versión explícita; el motor ya no prolonga silenciosamente 2026.
        for version, year in ((3, 2027), (4, 2028)):
            ParametroLegalNomina.objects.create(
                empresa=cls.company,
                nombre=f"Parámetro sintético {year}",
                version=version,
                vigente_desde=date(year, 1, 1),
                vigente_hasta=date(year, 12, 31),
                sfs_empleado=base.sfs_empleado,
                afp_empleado=base.afp_empleado,
                sfs_empleador=base.sfs_empleador,
                svds_empleador=base.svds_empleador,
                srl_fijo=base.srl_fijo,
                srl_variable=base.srl_variable,
                infotep_empleador=base.infotep_empleador,
                tope_sfs=base.tope_sfs,
                tope_svds=base.tope_svds,
                tope_srl=base.tope_srl,
                escala_isr=base.escala_isr,
                procedencia="MANUAL",
                estado_verificacion="PENDIENTE",
                motivo="Fixture sintético de regresión de calendario; no es una norma oficial.",
            )

    def setUp(self):
        self.client.force_login(self.user)

    def employee(self, code="EMP", salary="30000.01", *, start=date(2020, 1, 1), payment="QUINCENAL"):
        return Empleado.objects.create(
            empresa=self.company,
            codigo=code,
            nombres="Persona",
            apellidos=code,
            identificacion=f"ID-{code}",
            puesto=self.position,
            departamento=self.department,
            centro=self.center,
            fecha_ingreso=start,
            salario=Decimal(salary),
            frecuencia_salario="MENSUAL",
            frecuencia_pago=payment,
            estado="ACTIVO",
        )

    def period(self, cycle, fortnight, *, kind=None, employees=None, pay_date=None, nature="ORDINARIA"):
        last = monthrange(cycle.year, cycle.month)[1]
        start = cycle if fortnight == 1 else cycle.replace(day=16)
        end = cycle.replace(day=15 if fortnight == 1 else last)
        period = PeriodoNomina.objects.create(
            empresa=self.company,
            tipo=kind or self.kind,
            desde=start,
            hasta=end,
            ciclo=cycle,
            quincena=fortnight,
            corte_novedades=end,
            fecha_pago_prevista=pay_date or end,
            calendario_version="SINTETICO-1-15-16-FIN-V1",
            naturaleza=nature,
        )
        if employees is not None:
            period.empleados.set(employees)
        return period

    def pair(self, year=2026, month=8, *, employees=None):
        cycle = date(year, month, 1)
        return (
            self.period(cycle, 1, employees=employees),
            self.period(cycle, 2, employees=employees),
        )

    def test_pr2_03_base_semanal_separa_exentos_y_horas(self):
        from rrhh.models import HoraExtra

        emp = self.employee("SEM", "30000", payment="SEMANAL")
        kind = TipoNomina.objects.create(empresa=self.company, nombre="Semana", periodicidad="SEMANAL")
        p = PeriodoNomina.objects.create(
            empresa=self.company, tipo=kind, desde=date(2026, 8, 1), hasta=date(2026, 8, 7),
            fecha_pago_prevista=date(2026, 8, 7),
        )
        p.empleados.set([emp])
        for code, amount, affects in (("VARIABLE", "1000.01", True), ("EXENTO", "35.45", False)):
            concepto = ConceptoNomina.objects.create(
                empresa=self.company, codigo=code, nombre=code, tipo="INGRESO",
                cotiza_tss=affects, cotiza_infotep=affects, gravable=affects)
            if affects:
                variable = concepto
            NovedadNomina.objects.create(empresa=self.company, empleado=emp, periodo=p,
                                        concepto=concepto, monto=amount, estado="APROBADA")
        HoraExtra.objects.create(empresa=self.company, empleado=emp, fecha=p.desde, horas=1,
                                 monto="250.07", estado="APROBADA")
        d = process_payroll(empresa=self.company, periodo=p).detalles.get()
        bases = d.snapshot["bases"]
        self.assertEqual(d.ingresos, Decimal("8785.53"))
        self.assertEqual(Decimal(bases["tss_mensual"]), Decimal("34000.04"))
        self.assertEqual(Decimal(bases["infotep_mensual"]), Decimal("34000.04"))
        legal = ParametroLegalNomina.objects.get(
            empresa=self.company, vigente_desde__lte=p.desde, vigente_hasta__gte=p.hasta,
        )
        afp = money(Decimal("34000.04") * legal.afp_empleado)
        sfs = money(Decimal("34000.04") * legal.sfs_empleado)
        self.assertEqual(Decimal(bases["isr_mensual"]), Decimal("35000.32") - afp - sfs)
        self.assertEqual(d.afp_empleado, money(afp / 4))

        # El tope se aplica a la base mensual equivalente, antes de dividir.
        NovedadNomina.objects.create(
            empresa=self.company, empleado=emp, periodo=p, concepto=variable,
            monto=legal.tope_svds, estado="APROBADA",
        )
        d = process_payroll(empresa=self.company, periodo=p).detalles.get()
        tope = money(legal.tope_svds * legal.afp_empleado)
        self.assertEqual(d.afp_empleado, money(tope / 4))

    def test_exact_distribution_for_even_and_odd_cents_is_persisted(self):
        cases = (
            ("30000.00", "15000.00", "15000.00", 4),
            ("30000.01", "15000.01", "15000.00", 5),
            ("30000.03", "15000.02", "15000.01", 6),
        )
        for salary, expected_q1, expected_q2, month in cases:
            employee = self.employee(f"CENT-{month}", salary)
            q1, q2 = self.pair(2026, month, employees=[employee])
            first = process_payroll(empresa=self.company, periodo=q1).detalles.get(empleado=employee)
            second = process_payroll(empresa=self.company, periodo=q2).detalles.get(empleado=employee)
            self.assertEqual(first.salario_periodo, Decimal(expected_q1))
            self.assertEqual(second.salario_periodo, Decimal(expected_q2))
            self.assertEqual(first.salario_periodo + second.salario_periodo, Decimal(salary))
            first.refresh_from_db(); second.refresh_from_db()
            self.assertEqual(first.snapshot["salary_distribution"]["regla_reparto_version"], "MENSUAL_QUINCENAL_V1")
            self.assertEqual(first.snapshot["salary_distribution"]["referencia_id"], second.snapshot["salary_distribution"]["referencia_id"])

    def test_q2_before_q1_produces_the_same_distribution(self):
        employee = self.employee("INVERSE", "30000.01")
        q1, q2 = self.pair(2026, 4, employees=[employee])
        second = process_payroll(empresa=self.company, periodo=q2).detalles.get()
        first = process_payroll(empresa=self.company, periodo=q1).detalles.get()
        self.assertEqual((first.salario_periodo, second.salario_periodo), (Decimal("15000.01"), Decimal("15000.00")))
        self.assertEqual(ReferenciaSalarioCiclo.objects.filter(empleado=employee, ciclo=q1.ciclo).count(), 1)

    def test_recalculation_is_idempotent_and_does_not_create_receipts(self):
        employee = self.employee("RECALC")
        q1, _ = self.pair(2026, 5, employees=[employee])
        payroll = process_payroll(empresa=self.company, periodo=q1)
        detail = payroll.detalles.get()
        line_count = detail.lineas.count()
        reference_count = ReferenciaSalarioCiclo.objects.count()
        payroll_again = process_payroll(empresa=self.company, periodo=q1)
        self.assertEqual(payroll_again.pk, payroll.pk)
        self.assertEqual(payroll_again.detalles.count(), 1)
        self.assertEqual(payroll_again.detalles.get().lineas.count(), line_count)
        self.assertEqual(ReferenciaSalarioCiclo.objects.count(), reference_count)
        self.client.get(reverse("nomina:volante_pdf", args=[payroll.pk, detail.pk]))
        self.assertEqual(ReciboNomina.objects.count(), 0)

    def test_bonus_and_discount_in_q1_do_not_change_q2_salary_base(self):
        employee = self.employee("VARIABLE")
        q1, q2 = self.pair(2026, 6, employees=[employee])
        bonus = ConceptoNomina.objects.create(empresa=self.company, codigo="BONO-Q1", nombre="Bono", tipo="INGRESO")
        discount = ConceptoNomina.objects.create(empresa=self.company, codigo="DESC-Q1", nombre="Descuento", tipo="DEDUCCION")
        NovedadNomina.objects.create(empresa=self.company, empleado=employee, periodo=q1, concepto=bonus, monto=1000)
        NovedadNomina.objects.create(empresa=self.company, empleado=employee, periodo=q1, concepto=discount, monto=300)
        first = process_payroll(empresa=self.company, periodo=q1).detalles.get()
        second = process_payroll(empresa=self.company, periodo=q2).detalles.get()
        self.assertEqual(first.otros_ingresos, Decimal("1000.00"))
        self.assertEqual(first.otros_descuentos, Decimal("300.00"))
        self.assertEqual((first.salario_periodo, second.salario_periodo), (Decimal("15000.01"), Decimal("15000.00")))

    def test_calendar_supports_28_29_30_and_31_days(self):
        employee = self.employee("CALENDAR", "24000")
        for year, month, last_day in ((2026, 2, 28), (2028, 2, 29), (2026, 4, 30), (2026, 7, 31)):
            q1, q2 = self.pair(year, month, employees=[employee])
            self.assertEqual(q2.hasta.day, last_day)
            self.assertEqual(process_payroll(empresa=self.company, periodo=q1).detalles.get().salario_periodo, Decimal("12000.00"))
            self.assertEqual(process_payroll(empresa=self.company, periodo=q2).detalles.get().salario_periodo, Decimal("12000.00"))

    def test_missing_calendar_and_incompatible_payment_frequency_are_controlled(self):
        employee = self.employee("NO-CALENDAR", payment="MENSUAL")
        period = PeriodoNomina.objects.create(
            empresa=self.company, tipo=self.kind, desde=date(2026, 8, 1), hasta=date(2026, 8, 15)
        )
        with self.assertRaisesMessage(ValidationError, "obligatorio"):
            process_payroll(empresa=self.company, periodo=period)
        period.ciclo = date(2026, 8, 1)
        period.quincena = 1
        period.corte_novedades = period.hasta
        period.fecha_pago_prevista = period.hasta
        period.calendario_version = "SINTETICO"
        period.save()
        payroll = process_payroll(empresa=self.company, periodo=period)
        self.assertTrue(payroll.requiere_revision)
        self.assertEqual(payroll.detalles.count(), 0)
        self.assertIn("frecuencia de pago", payroll.incidencias_calculo.get().mensaje)

    def test_period_form_rejects_inverted_range_and_foreign_employee(self):
        other_user = User.objects.create_user("foreign-form")
        other_company = Empresa.objects.create(usuario=other_user, nombre="Empresa formulario")
        other_department = Departamento.objects.create(empresa=other_company, codigo="D", nombre="Departamento")
        other_position = Puesto.objects.create(empresa=other_company, codigo="P", nombre="Puesto")
        other_center = CentroTrabajo.objects.create(empresa=other_company, codigo="C", nombre="Centro")
        foreign_employee = Empleado.objects.create(
            empresa=other_company,
            codigo="FOREIGN-FORM",
            nombres="Fuera",
            apellidos="Tenant",
            identificacion="FOREIGN-FORM",
            puesto=other_position,
            departamento=other_department,
            centro=other_center,
            fecha_ingreso=date(2020, 1, 1),
            salario=30000,
            frecuencia_salario="MENSUAL",
            frecuencia_pago="QUINCENAL",
        )
        form = PeriodoForm(
            empresa=self.company,
            data={
                "tipo": self.kind.pk,
                "naturaleza": "ORDINARIA",
                "empleados": [foreign_employee.pk],
                "desde": "2027-07-15",
                "hasta": "2027-07-01",
                "ciclo": "2027-07-01",
                "quincena": "1",
                "corte_novedades": "2027-07-10",
                "fecha_pago_prevista": "2027-07-15",
                "calendario_version": "SINTETICO",
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn("empleados", form.errors)
        self.assertIn("hasta", form.errors)

    def test_calendar_pair_rejects_gaps_and_overlaps(self):
        employee = self.employee("BAD-CALENDAR")
        for suffix, first_end, second_start, expected in (
            ("GAP", 14, 16, "sin huecos"),
            ("OVERLAP", 16, 16, "no pueden solaparse"),
        ):
            kind = TipoNomina.objects.create(
                empresa=self.company, nombre=f"Calendario {suffix}", periodicidad="QUINCENAL"
            )
            cycle = date(2027, 8 if suffix == "GAP" else 9, 1)
            first = PeriodoNomina.objects.create(
                empresa=self.company,
                tipo=kind,
                desde=cycle,
                hasta=cycle.replace(day=first_end),
                ciclo=cycle,
                quincena=1,
                corte_novedades=cycle.replace(day=first_end),
                fecha_pago_prevista=cycle.replace(day=first_end),
                calendario_version="SINTETICO-INVALIDO",
            )
            second = PeriodoNomina.objects.create(
                empresa=self.company,
                tipo=kind,
                desde=cycle.replace(day=second_start),
                hasta=cycle.replace(day=monthrange(cycle.year, cycle.month)[1]),
                ciclo=cycle,
                quincena=2,
                corte_novedades=cycle.replace(day=monthrange(cycle.year, cycle.month)[1]),
                fecha_pago_prevista=cycle.replace(day=monthrange(cycle.year, cycle.month)[1]),
                calendario_version="SINTETICO-INVALIDO",
            )
            first.empleados.add(employee)
            second.empleados.add(employee)
            with self.assertRaisesMessage(ValidationError, expected):
                process_payroll(empresa=self.company, periodo=first)

    def test_payment_planned_next_month_does_not_change_accrual(self):
        employee = self.employee("NEXT-MONTH", "30000")
        period = self.period(date(2026, 8, 1), 2, employees=[employee], pay_date=date(2026, 9, 2))
        detail = process_payroll(empresa=self.company, periodo=period).detalles.get()
        self.assertEqual(detail.salario_periodo, Decimal("15000.00"))
        self.assertEqual(detail.snapshot["period"]["fecha_pago_prevista"], "2026-09-02")

    def test_salary_change_between_fortnights_requires_review(self):
        employee = self.employee("CHANGE", "30000")
        q1, q2 = self.pair(2026, 9, employees=[employee])
        first = process_payroll(empresa=self.company, periodo=q1).detalles.get()
        employee.salario = Decimal("32000")
        employee.save(update_fields=["salario"])
        second_payroll = process_payroll(empresa=self.company, periodo=q2)
        self.assertTrue(second_payroll.requiere_revision)
        self.assertFalse(second_payroll.detalles.exists())
        first.refresh_from_db()
        self.assertEqual(first.snapshot["employee"]["salario_mensual"], "30000.00")

    def test_approved_leave_overlaps_inclusively_without_silently_paying_full_salary(self):
        left, right, clear, draft = [self.employee(code) for code in ("LEFT", "RIGHT", "CLEAR", "DRAFT")]
        for person, start, end, state in (
            (left, date(2026, 9, 28), date(2026, 10, 1), "APROBADA"),
            (right, date(2026, 10, 15), date(2026, 10, 18), "APROBADA"),
            (clear, date(2026, 10, 16), date(2026, 10, 17), "APROBADA"),
            (draft, date(2026, 10, 3), date(2026, 10, 4), "BORRADOR"),
        ):
            LicenciaEmpleado.objects.create(
                empresa=self.company, empleado=person, desde=start, hasta=end, estado=state, tipo="LAB",
            )
        q1, _ = self.pair(2026, 10, employees=[left, right, clear, draft])
        payroll = process_payroll(empresa=self.company, periodo=q1)
        self.assertCountEqual(payroll.incidencias_calculo.values_list("empleado_id", flat=True), [left.pk, right.pk])
        self.assertCountEqual(payroll.detalles.values_list("empleado_id", flat=True), [clear.pk, draft.pk])
        self.assertTrue(payroll.requiere_revision)
        from .views import _version_periodo
        response = self.client.post(reverse("nomina:estado", args=[payroll.pk]), {"estado": "APROBADA", "version": _version_periodo(payroll.periodo, payroll)})
        self.assertEqual(response.status_code, 409)

    def test_partial_month_and_absence_are_localized_blockers(self):
        valid = self.employee("VALID")
        late = self.employee("LATE", start=date(2026, 10, 5))
        absent = self.employee("ABSENT")
        AusenciaEmpleado.objects.create(empresa=self.company, empleado=absent, fecha=date(2026, 10, 7))
        q1, _ = self.pair(2026, 10, employees=[valid, late, absent])
        payroll = process_payroll(empresa=self.company, periodo=q1)
        self.assertQuerySetEqual(payroll.detalles.values_list("empleado__codigo", flat=True), ["VALID"], ordered=False)
        self.assertEqual(payroll.incidencias_calculo.count(), 2)
        self.assertTrue(payroll.requiere_revision)
        from .views import _version_periodo
        response = self.client.post(reverse("nomina:estado", args=[payroll.pk]), {"estado": "APROBADA", "version": _version_periodo(payroll.periodo, payroll)})
        self.assertEqual(response.status_code, 409)

    def test_disjoint_groups_and_other_company_do_not_create_false_duplicates(self):
        first_employee = self.employee("GROUP-A")
        second_employee = self.employee("GROUP-B")
        cycle = date(2026, 11, 1)
        period_a = self.period(cycle, 1, employees=[first_employee])
        period_b = self.period(cycle, 1, employees=[second_employee])
        self.assertFalse(process_payroll(empresa=self.company, periodo=period_a).requiere_revision)
        self.assertFalse(process_payroll(empresa=self.company, periodo=period_b).requiere_revision)
        other_user = User.objects.create_user("other-company")
        other_company = Empresa.objects.create(usuario=other_user, nombre="Otra", modulo_nomina=True)
        other_department = Departamento.objects.create(empresa=other_company, codigo="O", nombre="Otro")
        other_position = Puesto.objects.create(empresa=other_company, codigo="O", nombre="Otro")
        other_center = CentroTrabajo.objects.create(empresa=other_company, codigo="O", nombre="Otro")
        Empleado.objects.create(empresa=other_company, codigo="FOREIGN", nombres="Otra", apellidos="Persona", identificacion="FOREIGN", puesto=other_position, departamento=other_department, centro=other_center, fecha_ingreso=date(2020, 1, 1), salario=30000, frecuencia_pago="QUINCENAL")
        self.assertFalse(Nomina.objects.filter(empresa=self.company, detalles__empleado__empresa=other_company).exists())

    def test_overlapping_ordinary_period_for_same_employee_is_blocked(self):
        employee = self.employee("OVERLAP")
        kind_b = TipoNomina.objects.create(empresa=self.company, nombre="Duplicada", periodicidad="QUINCENAL")
        cycle = date(2026, 12, 1)
        first = self.period(cycle, 1, employees=[employee])
        duplicate = self.period(cycle, 1, kind=kind_b, employees=[employee])
        process_payroll(empresa=self.company, periodo=first)
        duplicate_payroll = process_payroll(empresa=self.company, periodo=duplicate)
        self.assertTrue(duplicate_payroll.requiere_revision)
        self.assertIn("solapa", duplicate_payroll.incidencias_calculo.get().mensaje)

    def test_historical_ambiguous_fortnight_is_not_completed_from_current_salary(self):
        employee = self.employee("HISTORICAL")
        q1, q2 = self.pair(2027, 1, employees=[employee])
        first = process_payroll(empresa=self.company, periodo=q1).detalles.get()
        ReferenciaSalarioCiclo.objects.get(empleado=employee, ciclo=q1.ciclo).delete()
        snapshot = first.snapshot
        snapshot.pop("salary_distribution")
        first.snapshot = snapshot
        first.save(update_fields=["snapshot"])
        second = process_payroll(empresa=self.company, periodo=q2)
        self.assertTrue(second.requiere_revision)
        self.assertIn("histórica", second.incidencias_calculo.get().mensaje)

    def test_approved_history_stays_frozen_after_master_change(self):
        employee = self.employee("FROZEN", "30000")
        q1, _ = self.pair(2027, 2, employees=[employee])
        payroll = process_payroll(empresa=self.company, periodo=q1)
        detail = payroll.detalles.get()
        payroll.estado = "APROBADA"
        payroll.save(update_fields=["estado"])
        employee.salario = Decimal("40000")
        employee.save(update_fields=["salario"])
        detail.refresh_from_db()
        self.assertEqual(detail.salario_periodo, Decimal("15000.00"))
        self.assertEqual(detail.snapshot["employee"]["salario_mensual"], "30000.00")
        with self.assertRaisesMessage(ValidationError, "no puede recalcularse"):
            process_payroll(empresa=self.company, periodo=q1)

    def test_summary_marks_missing_fortnight_as_projection(self):
        employee = self.employee("SUMMARY")
        q1, _ = self.pair(2027, 3, employees=[employee])
        payroll = process_payroll(empresa=self.company, periodo=q1)
        summary = resumen_ciclo_quincenal(payroll)[0]
        self.assertFalse(summary["q1_proyectada"])
        self.assertTrue(summary["q2_proyectada"])
        self.assertEqual(summary["total"], Decimal("30000.01"))
        self.assertEqual(summary["diferencia"], Decimal("0.00"))

    def test_other_supported_frequencies_remain_compatible(self):
        employee = self.employee("OTHER-FREQ", "30000", payment="MENSUAL")
        monthly_type = TipoNomina.objects.create(empresa=self.company, nombre="Mensual", periodicidad="MENSUAL")
        monthly = PeriodoNomina.objects.create(empresa=self.company, tipo=monthly_type, desde=date(2027, 4, 1), hasta=date(2027, 4, 30))
        self.assertEqual(salario_ordinario_periodo(employee, monthly), Decimal("30000.00"))
        employee.frecuencia_salario = "QUINCENAL"
        employee.frecuencia_pago = "QUINCENAL"
        employee.salario = Decimal("15000")
        employee.save(update_fields=["frecuencia_salario", "frecuencia_pago", "salario"])
        q1 = self.period(date(2027, 5, 1), 1, employees=[employee])
        self.assertEqual(salario_ordinario_periodo(employee, q1), Decimal("15000.00"))

    def test_duplicate_employee_scope_and_cross_tenant_url(self):
        employee = self.employee("SECURITY")
        q1, _ = self.pair(2027, 6, employees=[employee])
        payroll = process_payroll(empresa=self.company, periodo=q1)
        duplicate = self.period(q1.ciclo, 1, employees=[employee])
        with self.assertRaisesMessage(ValidationError, "Ya existe esta quincena"):
            process_payroll(empresa=self.company, periodo=duplicate)

        outsider = User.objects.create_superuser("outsider", "outsider@example.test", "test")
        Empresa.objects.create(usuario=outsider, nombre="Tenant ajeno", modulo_nomina=True)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse("nomina:detalle", args=[payroll.pk])).status_code, 404)
