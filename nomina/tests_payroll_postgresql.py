from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from unittest import SkipTest
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.auth.models import Permission
from django.db import connection, connections
from django.test import TransactionTestCase
from django.urls import reverse

from conduces.models import Empresa
from rrhh.models import CentroTrabajo, Departamento, Empleado, Puesto

from .loan_services import prepare_loan, provision_payroll_loans
from .models import (
    AsignacionConceptoEmpleado,
    ConceptoNomina,
    ConsultaParametroOficial,
    CuotaPrestamoEmpleado,
    Nomina,
    ObligacionMensualNomina,
    PeriodoNomina,
    PrestamoEmpleado,
    PropuestaParametroOficial,
    ReferenciaSalarioCiclo,
    TipoNomina,
)
from .official_parameters import apply_official_update
from .parameter_catalog import content_hash
from .payroll_engine import _canonical_concepts, ensure_legal_parameters, process_payroll


class BiweeklyPayrollPostgreSQLConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connection.vendor != "postgresql":
            raise SkipTest("Requiere una base PostgreSQL aislada.")

    def setUp(self):
        self.user = User.objects.create_user("payroll-pg")
        self.company = Empresa.objects.create(usuario=self.user, nombre="Payroll PG", modulo_nomina=True)
        department = Departamento.objects.create(empresa=self.company, codigo="ADM", nombre="Administración")
        position = Puesto.objects.create(empresa=self.company, codigo="ANA", nombre="Analista")
        center = CentroTrabajo.objects.create(empresa=self.company, codigo="SDQ", nombre="Principal")
        self.employee = Empleado.objects.create(
            empresa=self.company,
            codigo="PG-001",
            nombres="Prueba",
            apellidos="PostgreSQL",
            identificacion="PG-001",
            puesto=position,
            departamento=department,
            centro=center,
            fecha_ingreso=date(2020, 1, 1),
            salario=Decimal("30000.01"),
            frecuencia_salario="MENSUAL",
            frecuencia_pago="QUINCENAL",
            estado="ACTIVO",
        )
        kind = TipoNomina.objects.create(empresa=self.company, nombre="Quincenal", periodicidad="QUINCENAL")
        self.periods = []
        for fortnight, start, end in (
            (1, date(2026, 8, 1), date(2026, 8, 15)),
            (2, date(2026, 8, 16), date(2026, 8, 31)),
        ):
            period = PeriodoNomina.objects.create(
                empresa=self.company,
                tipo=kind,
                desde=start,
                hasta=end,
                ciclo=date(2026, 8, 1),
                quincena=fortnight,
                corte_novedades=end,
                fecha_pago_prevista=end,
                calendario_version="PG-SINTETICO-V1",
            )
            period.empleados.add(self.employee)
            self.periods.append(period)
        ensure_legal_parameters(self.company, date(2026, 8, 31))
        _canonical_concepts(self.company)

    def test_pr2_02_confirmacion_durante_recalculo_no_mezcla_importe_y_version(self):
        from queue import Queue
        from time import monotonic, sleep

        from django.contrib.humanize.templatetags.humanize import intcomma
        from django.template.defaultfilters import floatformat

        from . import views
        from .models import ConceptoNomina, NovedadNomina

        period = self.periods[0]
        payroll = process_payroll(empresa=self.company, periodo=period)
        old_net = payroll.total_neto
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="nomina", codename__in=("view_nomina", "change_nomina"),
        ))
        self.client.force_login(self.user)
        url = reverse("nomina:accion_periodo", args=[period.pk, "aprobar"])
        original = self.client.get(url)
        self.assertEqual(original.status_code, 200)
        token = original.context["version"]
        bonus = ConceptoNomina.objects.create(
            empresa=self.company, codigo="PR2_02", nombre="Bono prueba", tipo="INGRESO",
        )
        NovedadNomina.objects.create(
            empresa=self.company, empleado=self.employee, periodo=period, concepto=bonus,
            monto=1000, estado="APROBADA",
        )
        backend = Queue()
        version = views._version_periodo

        def recalculate():
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backend.put(cursor.fetchone()[0])
                return process_payroll(empresa=self.company, periodo=period).total_neto
            finally:
                connections.close_all()

        def during_read(p, n):
            # Intercalar el escritor entre la cabecera leída y la huella real.
            # No basta con que el hilo se haya iniciado: comprobar el bloqueo en PG.
            jobs.append(pool.submit(recalculate))
            writer = backend.get(timeout=10)
            limit = monotonic() + 15
            with connection.cursor() as cursor:
                while not jobs[0].done():
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [writer])
                    if cursor.fetchone()[0]:
                        break
                    if monotonic() >= limit:
                        self.fail("El recálculo no alcanzó el punto de exclusión.")
                    sleep(0.01)
            return version(p, n)

        jobs = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            with patch.object(views, "_version_periodo", side_effect=during_read):
                shown = self.client.get(url)
            new_net = jobs[0].result(timeout=30)

        self.assertEqual(shown.status_code, 200)
        self.assertNotEqual(new_net, old_net)
        self.assertContains(shown, "Neto RD$ " + intcomma(floatformat(old_net, 2)))
        self.assertContains(shown, f'name="version" type="hidden" value="{token}"')
        self.assertEqual(shown.context["version"], token)
        self.assertEqual(self.client.post(url, {"estado": "APROBADA", "version": token}).status_code, 409)
        payroll.refresh_from_db()
        self.assertEqual((payroll.estado, payroll.total_neto), ("CALCULADA", new_net))
        current = self.client.get(url)
        self.assertContains(current, "Neto RD$ " + intcomma(floatformat(new_net, 2)))
        fresh = current.context["version"]
        self.assertNotEqual(fresh, token)
        self.assertEqual(self.client.post(url, {"estado": "APROBADA", "version": fresh}).status_code, 302)
        payroll.refresh_from_db()
        self.assertEqual((payroll.estado, payroll.total_neto), ("APROBADA", new_net))

    def test_q1_y_q2_concurrentes_share_one_salary_reference(self):
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                payroll = process_payroll(empresa=self.company, periodo=self.periods[index])
                return payroll.detalles.get().salario_periodo
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            amounts = list(executor.map(run, (0, 1)))
        self.assertEqual(sum(amounts, Decimal("0")), Decimal("30000.01"))
        self.assertEqual(
            ReferenciaSalarioCiclo.objects.filter(
                empresa=self.company, empleado=self.employee, ciclo=date(2026, 8, 1)
            ).count(),
            1,
        )

    def test_q1_y_q2_concurrentes_share_one_monthly_obligation(self):
        concept = ConceptoNomina.objects.create(
            empresa=self.company, codigo="PG-DESC", nombre="Descuento mensual", tipo="DEDUCCION"
        )
        assignment = AsignacionConceptoEmpleado.objects.create(
            empresa=self.company, empleado=self.employee, concepto=concept,
            metodo_calculo="FIJO", base_calculo="IMPORTE_EXPLICITO", unidad="MENSUAL",
            distribucion="AMBAS", importe=Decimal("100.01"), vigente_desde=date(2026, 8, 1),
            fundamento="Fixture PostgreSQL",
        )
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                return process_payroll(empresa=self.company, periodo=self.periods[index]).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(run, (0, 1)))
        obligation = ObligacionMensualNomina.objects.get(asignacion=assignment)
        self.assertEqual((obligation.programado_q1, obligation.programado_q2), (Decimal("50.01"), Decimal("50.00")))
        self.assertEqual(obligation.aplicaciones.count(), 2)

    def test_two_batches_cannot_reserve_same_loan_period(self):
        loan = PrestamoEmpleado(
            empresa=self.company, empleado=self.employee, principal=Decimal("90"), saldo=0,
            cuotas=3, monto_cuota=0, estado="ACTIVO",
        )
        prepare_loan(loan, usuario=self.user)
        kind = TipoNomina.objects.create(empresa=self.company, nombre="Lote paralelo", periodicidad="QUINCENAL")
        second_period = PeriodoNomina.objects.create(
            empresa=self.company, tipo=kind, desde=self.periods[0].desde, hasta=self.periods[0].hasta,
            ciclo=self.periods[0].ciclo, quincena=1, corte_novedades=self.periods[0].hasta,
            fecha_pago_prevista=self.periods[0].hasta, calendario_version="PG-SINTETICO-V1",
        )
        payrolls = (
            Nomina.objects.create(empresa=self.company, periodo=self.periods[0], numero="PG-A"),
            Nomina.objects.create(empresa=self.company, periodo=second_period, numero="PG-B"),
        )
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait()
                total, _ = provision_payroll_loans(payroll=payrolls[index], employee=self.employee)
                return total
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            totals = list(executor.map(run, (0, 1)))
        self.assertEqual(sorted(totals), [Decimal("0.00"), Decimal("30.00")])
        self.assertEqual(CuotaPrestamoEmpleado.objects.filter(prestamo=loan).count(), 1)

    @patch("nomina.official_parameters.timezone.localdate", return_value=date(2026, 8, 30))
    def test_approval_racing_adoption_freezes_a_single_version_or_requires_recalculation(self, _localdate):
        payroll = process_payroll(empresa=self.company, periodo=self.periods[1])
        frozen = payroll.snapshot_reglas
        consultation = ConsultaParametroOficial.objects.create(
            empresa=self.company, iniciada_por=self.user, estado="OK", version_base=frozen["version"],
        )
        proposal = PropuestaParametroOficial.objects.create(
            consulta=consultation, fuente="TSS", documento="Fixture PG", vigente_desde=date(2026, 8, 31),
            fuente_url="https://www.tss.gob.do/preguntas-frecuentes/", payload={"tope_sfs": "233000.00"},
            contenido_hash=content_hash({"tope_sfs": "233000.00"}), evidencia_hash="c" * 64, estado="PENDIENTE",
        )
        self.user.user_permissions.add(Permission.objects.get(
            content_type__app_label="nomina", codename="change_nomina"
        ))
        self.client.force_login(self.user)
        url = reverse("nomina:estado", args=[payroll.pk])
        from .views import _version_periodo

        version = _version_periodo(payroll.periodo, payroll)
        barrier = Barrier(2)

        def run(index):
            connections.close_all()
            try:
                barrier.wait(timeout=15)
                if index:
                    return apply_official_update(empresa=self.company, consultation=consultation, usuario=self.user).pk
                return self.client.post(url, {"estado": "APROBADA", "version": version}).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            status, updated = list(executor.map(run, (0, 1)))
        payroll.refresh_from_db()
        proposal.refresh_from_db()
        self.assertEqual(proposal.parametro_aplicado_id, updated)
        self.assertNotEqual(frozen["id"], updated)
        self.assertEqual(payroll.snapshot_reglas, frozen)
        self.assertIn((status, payroll.estado), {(302, "APROBADA"), (409, "CALCULADA")})
        if status == 409:
            self.assertContains(self.client.post(url, {"estado": "APROBADA", "version": version}), "Recalcule", status_code=409)

    @patch("nomina.official_parameters.timezone.localdate", return_value=date(2026, 8, 30))
    def test_same_official_proposal_is_adopted_once_concurrently(self, _localdate):
        current = ensure_legal_parameters(self.company, date(2026, 8, 30))
        consultation = ConsultaParametroOficial.objects.create(
            empresa=self.company, iniciada_por=self.user, estado="OK", version_base=current.version
        )
        PropuestaParametroOficial.objects.create(
            consulta=consultation, fuente="TSS", documento="Fixture PG",
            fuente_url="https://www.tss.gob.do/preguntas-frecuentes/", vigente_desde=date(2026, 8, 31),
            payload={"tope_sfs": "233000.00"}, contenido_hash=content_hash({"tope_sfs": "233000.00"}),
            evidencia_hash="b" * 64, estado="PENDIENTE",
        )
        barrier = Barrier(2)

        def run(_index):
            connections.close_all()
            try:
                barrier.wait()
                return apply_official_update(
                    empresa=self.company, consultation=consultation, usuario=self.user
                ).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            ids = list(executor.map(run, (0, 1)))
        self.assertEqual(ids[0], ids[1])
