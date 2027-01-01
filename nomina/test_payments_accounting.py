from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from conduces.models import Empresa
from contabilidad.models import (
    AsientoContable,
    CuentaContable,
    DiarioContable,
    LineaAsientoContable,
    PeriodoContable,
    PlanCuenta,
    ReglaContabilizacion,
)
from core.application.operation_context import OperationContext
from documentos.models import Documento
from rrhh.models import CentroTrabajo, Departamento, Empleado, Puesto
from tesoreria.models import (
    Caja,
    ConciliacionBancaria,
    CuentaBancariaEmpresa,
    ImportacionExtractoBancario,
    LineaExtractoBancario,
    MovimientoTesoreria,
)

from .models import (
    ConceptoNomina,
    DetalleNominaEmpleado,
    HistorialPagoNomina,
    Nomina,
    ObligacionPagoNomina,
    PagoNomina,
    PeriodoNomina,
    ReciboNomina,
    RegaliaPascual,
    TipoNomina,
    LineaDetalleNomina,
)
from .payment_services import (
    adjust_annual_entitlement,
    archive_approved_payslip,
    check_internal_consistency,
    ensure_payroll_obligation,
    ensure_regalia_obligation,
    generate_payment_document,
    recognize_obligation,
    reconcile_payment,
    register_payment,
    reverse_payment,
    unreconcile_payment,
)


class PayrollPaymentsAccountingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser("payroll-finance", "payroll@example.test", "test")
        cls.company = Empresa.objects.create(
            usuario=cls.user, nombre="Pagos Nómina Sintética", rnc="101070071", modulo_nomina=True
        )
        department = Departamento.objects.create(empresa=cls.company, codigo="FIN", nombre="Finanzas")
        position = Puesto.objects.create(empresa=cls.company, codigo="ANA", nombre="Analista")
        center = CentroTrabajo.objects.create(empresa=cls.company, codigo="SDQ", nombre="Principal")
        cls.employee = Empleado.objects.create(
            empresa=cls.company, codigo="EMP-000001", nombres="Ada", apellidos="Prueba",
            identificacion="00100000001", puesto=position, departamento=department, centro=center,
            fecha_ingreso=date(2024, 1, 1), salario=Decimal("20000.00"),
        )
        payroll_type = TipoNomina.objects.create(
            empresa=cls.company, nombre="Mensual", periodicidad="MENSUAL"
        )
        period = PeriodoNomina.objects.create(
            empresa=cls.company, tipo=payroll_type, desde=date(2026, 12, 1),
            hasta=date(2026, 12, 31), estado="CERRADO",
        )
        cls.payroll = Nomina.objects.create(
            empresa=cls.company, numero="NOM-2026-12", periodo=period, estado="APROBADA",
            total_ingresos=Decimal("10000.00"), total_deducciones=Decimal("1000.00"),
            total_neto=Decimal("9000.00"), total_aportes_patronales=Decimal("2000.00"),
        )
        cls.detail = DetalleNominaEmpleado.objects.create(
            nomina=cls.payroll, empleado=cls.employee, ingresos=Decimal("10000.00"),
            deducciones=Decimal("1000.00"), aportes=Decimal("2000.00"), neto=Decimal("9000.00"),
            salario_periodo=Decimal("10000.00"), afp_empleado=Decimal("300.00"),
            sfs_empleado=Decimal("300.00"), isr=Decimal("200.00"),
            otros_descuentos=Decimal("200.00"), snapshot={
                "employee": {
                    "nombre": "Ada Prueba", "codigo": "EMP-000001", "identificacion": "00100000001",
                    "puesto": "Analista", "fecha_ingreso": "2024-01-01", "salario_origen": "20000.00",
                    "salario_mensual": "20000.00", "frecuencia_salario": "MENSUAL",
                    "frecuencia_pago": "MENSUAL",
                },
                "period": {"desde": "2026-12-01", "hasta": "2026-12-31", "quincena": None,
                           "fecha_pago_prevista": "2026-12-31"},
                "salary_distribution": {"regla_reparto_version": "TEST"},
            },
        )
        currency = Moneda.objects.create(codigo="DOP", nombre="Peso dominicano", simbolo="RD$")
        cls.currency = MonedaEmpresa.objects.create(
            empresa=cls.company, moneda=currency, activa=True, es_base=True
        )
        cls.bank = CuentaBancariaEmpresa.objects.create(
            empresa=cls.company, banco="Banco CI", numero_enmascarado="***1234",
            moneda=cls.currency, saldo=Decimal("100000.00"), activa=True,
        )
        cls.cash = Caja.objects.create(
            empresa=cls.company, codigo="CAJA", nombre="Caja CI", moneda=cls.currency,
            saldo=Decimal("100000.00"),
        )
        cls.plan = PlanCuenta.objects.create(
            empresa=cls.company, codigo="PC", nombre="Plan CI", creado_por=cls.user
        )
        accounts = (
            ("5101", "Gasto salarios", "GASTO", "DEBITO"),
            ("5102", "Gasto aportes", "GASTO", "DEBITO"),
            ("5103", "Gasto regalía", "GASTO", "DEBITO"),
            ("2101", "Neto por pagar", "PASIVO", "CREDITO"),
            ("2102", "Deducciones por pagar", "PASIVO", "CREDITO"),
            ("2103", "Aportes por pagar", "PASIVO", "CREDITO"),
            ("2104", "Regalía por pagar", "PASIVO", "CREDITO"),
            ("1101", "Banco", "ACTIVO", "DEBITO"),
            ("1102", "Préstamos empleados", "ACTIVO", "DEBITO"),
        )
        for code, name, kind, nature in accounts:
            CuentaContable.objects.create(
                empresa=cls.company, plan=cls.plan, codigo=code, nombre=name, tipo=kind,
                naturaleza=nature, creado_por=cls.user,
            )
        PeriodoContable.objects.create(
            empresa=cls.company, anio=2026, mes=12, fecha_inicio=date(2026, 12, 1),
            fecha_fin=date(2026, 12, 31), estado="ABIERTO", creado_por=cls.user,
        )
        DiarioContable.objects.create(
            empresa=cls.company, codigo="GENERAL", nombre="General", activo=True,
            creado_por=cls.user,
        )
        ReglaContabilizacion.objects.create(
            empresa=cls.company, evento="NOMINA_RECONOCIMIENTO", version=1, activa=True,
            configuracion={
                "gasto_salarios": "5101", "gasto_aportes": "5102", "pasivo_neto": "2101",
                "pasivo_deducciones": "2102", "pasivo_aportes": "2103",
            }, creado_por=cls.user,
        )
        ReglaContabilizacion.objects.create(
            empresa=cls.company, evento="REGALIA_RECONOCIMIENTO", version=1, activa=True,
            configuracion={"gasto_regalia": "5103", "pasivo_regalia": "2104"},
            creado_por=cls.user,
        )
        ReglaContabilizacion.objects.create(
            empresa=cls.company, evento="PAGO_NOMINA", version=1, activa=True,
            configuracion={"debito": "2101", "credito": "1101"}, creado_por=cls.user,
        )
        ReglaContabilizacion.objects.create(
            empresa=cls.company, evento="PAGO_REGALIA", version=1, activa=True,
            configuracion={"debito": "2104", "credito": "1101"}, creado_por=cls.user,
        )

    def setUp(self):
        self.context = OperationContext(empresa=self.company, usuario=self.user, origen="test")
        # La reversión canónica usa la fecha de hoy, no la del asiento de origen.
        clock = patch("contabilidad.services.timezone.localdate", return_value=date(2026, 12, 22))
        clock.start()
        self.addCleanup(clock.stop)

    def obligation(self):
        obligation = ensure_payroll_obligation(context=self.context, detail=self.detail)
        return recognize_obligation(context=self.context, obligation=obligation)

    def test_recognition_separates_gross_deductions_net_and_contributions(self):
        obligation = self.obligation()
        entry = AsientoContable.objects.get(pk=obligation.asiento_reconocimiento_id)
        self.assertEqual(entry.total_debito, Decimal("12000.00"))
        self.assertEqual(entry.total_credito, Decimal("12000.00"))
        values = {line.cuenta.codigo: (line.debito, line.credito) for line in entry.lineas.all()}
        self.assertEqual(values["5101"], (Decimal("10000.00"), Decimal("0.00")))
        self.assertEqual(values["2101"], (Decimal("0.00"), Decimal("9000.00")))
        self.assertEqual(values["2102"], (Decimal("0.00"), Decimal("1000.00")))
        self.assertEqual(values["5102"], (Decimal("2000.00"), Decimal("0.00")))
        self.assertEqual(values["2103"], (Decimal("0.00"), Decimal("2000.00")))
        self.assertEqual(recognize_obligation(context=self.context, obligation=obligation).asiento_reconocimiento_id, entry.pk)

    def test_deduction_concept_uses_configured_counterparty_without_new_expense(self):
        concept = ConceptoNomina.objects.create(
            empresa=self.company, codigo="PRESTAMO", nombre="Recuperación préstamo",
            tipo="DEDUCCION", origen="PRESTAMO",
        )
        LineaDetalleNomina.objects.create(
            detalle=self.detail, concepto=concept, monto=Decimal("1000.00"),
            snapshot={"fuente": "prestamo", "cuota_id": 1},
        )
        rule = ReglaContabilizacion.objects.get(
            empresa=self.company, evento="NOMINA_RECONOCIMIENTO"
        )
        rule.configuracion = {**rule.configuracion, "pasivos_conceptos": {"PRESTAMO": "1102"}}
        rule.save(update_fields=("configuracion",))
        obligation = self.obligation()
        entry = AsientoContable.objects.get(pk=obligation.asiento_reconocimiento_id)
        loan_line = entry.lineas.get(cuenta__codigo="1102")
        self.assertEqual(loan_line.credito, Decimal("1000.00"))
        self.assertFalse(entry.lineas.filter(cuenta__codigo="2102").exists())
        self.assertEqual(entry.total_debito, Decimal("12000.00"))

    def test_missing_account_mapping_blocks_payment_without_partial_accounting(self):
        ReglaContabilizacion.objects.filter(
            empresa=self.company, evento="NOMINA_RECONOCIMIENTO"
        ).update(configuracion={"gasto_salarios": "5101"})
        obligation = ensure_payroll_obligation(context=self.context, detail=self.detail)
        recognize_obligation(context=self.context, obligation=obligation)
        obligation.refresh_from_db()
        self.assertIsNone(obligation.asiento_reconocimiento_id)
        self.assertIsNone(obligation.reconocida_en)
        self.assertIn("incompleta", obligation.incidencia)
        self.assertFalse(AsientoContable.objects.filter(
            empresa=self.company, origen_tipo="NOMINA_RECONOCIMIENTO"
        ).exists())
        with self.assertRaisesMessage(ValidationError, "incompleta"):
            register_payment(
                context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
                method="TRANSFERENCIA", idempotency_key="blocked-mapping", account=self.bank,
            )

    def test_closed_accounting_period_blocks_recognition_without_partial_entry(self):
        PeriodoContable.objects.filter(empresa=self.company, anio=2026, mes=12).update(estado="CERRADO")
        obligation = ensure_payroll_obligation(context=self.context, detail=self.detail)
        recognize_obligation(context=self.context, obligation=obligation)
        obligation.refresh_from_db()
        self.assertIn("periodo contable abierto", obligation.incidencia)
        self.assertIsNone(obligation.asiento_reconocimiento_id)
        self.assertFalse(AsientoContable.objects.filter(
            empresa=self.company, origen_tipo="NOMINA_RECONOCIMIENTO"
        ).exists())

    def test_pr2_06_descarga_soporte_revalida_disponibilidad(self):
        from io import BytesIO
        from django.contrib.auth.models import Permission

        pago = register_payment(
            context=self.context, obligation=self.obligation(), amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="payroll-media", account=self.bank,
        )
        pago.soporte = "nomina/pagos/soportes/prueba.pdf"
        pago.save(update_fields=["soporte"])
        self.user.is_superuser = self.user.is_staff = False
        self.user.save()
        permiso = Permission.objects.get(content_type__app_label="nomina", codename="view_pagonomina")
        self.user.user_permissions.add(permiso)
        self.client.force_login(self.user)
        path = "/media/" + pago.soporte.name
        detalle = reverse("nomina:pago_detalle", args=[pago.pk])
        with patch.object(pago.soporte.storage, "open", side_effect=lambda *a: BytesIO(b"prueba")) as opened:
            self.assertEqual(self.client.get(path).status_code, 200)
            opened.reset_mock()
            self.assertEqual(self.client.get(detalle).status_code, 200)
            self.company.activa = False
            self.company.save(update_fields=["activa"])
            self.assertIn(self.client.get(path).status_code, (403, 404))
            self.assertIn(self.client.get(detalle).status_code, (403, 404))
            self.company.activa = True
            self.company.modulo_nomina = False
            self.company.save(update_fields=["activa", "modulo_nomina"])
            self.assertIn(self.client.get(path).status_code, (403, 404))
            self.company.modulo_nomina = True
            self.company.save(update_fields=["modulo_nomina"])
            with patch("rrhh.access.estado_acceso_modulo_request", return_value=(False, True)):
                self.assertIn(self.client.get(path).status_code, (403, 404))
            with self.settings(SASTRE_PILOTO_CONSULTA=f"{self.user.pk}:7:{self.company.pk}"):
                # El piloto captura su configuración cuando se construye el middleware.
                piloto = self.client_class()
                piloto.force_login(self.user)
                self.assertIn(piloto.get(path).status_code, (403, 404))
            self.user.user_permissions.remove(permiso)
            self.assertIn(self.client.get(path).status_code, (403, 404))
            otro = User.objects.create_user("soportes-otro")
            Empresa.objects.create(usuario=otro, nombre="Otra", modulo_nomina=True)
            otro.user_permissions.add(permiso)
            self.client.force_login(otro)
            self.assertIn(self.client.get(path).status_code, (403, 404))
            opened.assert_not_called()

    def test_partial_full_idempotency_payload_conflict_and_overpayment(self):
        obligation = self.obligation()
        first = register_payment(
            context=self.context, obligation=obligation, amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="payroll-1", account=self.bank,
        )
        same = register_payment(
            context=self.context, obligation=obligation, amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="payroll-1", account=self.bank,
        )
        self.assertEqual(first.pk, same.pk)
        with self.assertRaisesMessage(ValidationError, "contenido diferente"):
            register_payment(
                context=self.context, obligation=obligation, amount="3000", date=date(2026, 12, 20),
                method="TRANSFERENCIA", idempotency_key="payroll-1", account=self.bank,
            )
        with self.assertRaisesMessage(ValidationError, "excede"):
            register_payment(
                context=self.context, obligation=obligation, amount="5000.01",
                date=date(2026, 12, 21), method="TRANSFERENCIA",
                idempotency_key="payroll-overpay", account=self.bank,
            )
        self.assertEqual(PagoNomina.objects.filter(obligacion=obligation).count(), 1)
        second = register_payment(
            context=self.context, obligation=obligation, amount="5000", date=date(2026, 12, 21),
            method="TRANSFERENCIA", idempotency_key="payroll-2", account=self.bank,
        )
        obligation.refresh_from_db()
        self.assertEqual(obligation.estado, "PAGADA")
        self.assertEqual(obligation.importe_pagado, Decimal("9000.00"))
        self.assertEqual(PagoNomina.objects.filter(obligacion=obligation).count(), 2)
        self.assertNotEqual(first.movimiento_tesoreria_id, second.movimiento_tesoreria_id)
        from nomina.documents import payment_receipt_pdf
        # Primera impresión diferida hasta después del segundo pago.
        with patch("nomina.documents._build_pdf", side_effect=lambda title, org, body: body):
            table = next(node for node in payment_receipt_pdf(first) if hasattr(node, "_cellvalues"))
            cells = dict(table._cellvalues)
            self.assertEqual(cells["Importe reconocido entonces"], "RD$ 9,000.00")
            self.assertEqual(cells["Saldo tras este pago"], "RD$ 5,000.00")
            self.assertEqual(cells["Aplicación"], "Parcial")
            full = next(node for node in payment_receipt_pdf(second) if hasattr(node, "_cellvalues"))
            self.assertEqual(dict(full._cellvalues)["Saldo tras este pago"], "RD$ 0.00")
            self.assertEqual(dict(full._cellvalues)["Aplicación"], "Completa")
        self.assertTrue(check_internal_consistency(obligation)["cuadra"])
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("nomina:pago_detalle", args=[first.pk])), "Control interno")
        first.aplicacion_movimiento.monto = Decimal("3999")
        first.aplicacion_movimiento.save(update_fields=("monto",))
        self.assertFalse(check_internal_consistency(obligation)["cuadra"])

    def test_mismatched_instrument_or_missing_payslip_evidence_produces_no_effect(self):
        obligation = self.obligation()
        for method, source in (("TRANSFERENCIA", {"cash": self.cash}), ("EFECTIVO", {"account": self.bank})):
            with self.assertRaises(ValidationError):
                register_payment(
                    context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
                    method=method, idempotency_key="invalid-instrument", **source,
                )
        self.detail.snapshot = {}
        self.detail.save(update_fields=("snapshot",))
        with self.assertRaisesMessage(ValidationError, "histórica"):
            archive_approved_payslip(context=self.context, detail=self.detail)
        self.assertFalse(ReciboNomina.objects.exists())
        self.assertFalse(MovimientoTesoreria.objects.exists())

    def test_inactive_source_after_opening_form_is_controlled_and_atomic(self):
        obligation = self.obligation()
        stale = CuentaBancariaEmpresa.objects.get(pk=self.bank.pk)
        CuentaBancariaEmpresa.objects.filter(pk=stale.pk).update(activa=False)
        entries = AsientoContable.objects.count()
        with self.assertRaisesMessage(ValidationError, "cuenta bancaria"):
            register_payment(
                context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
                method="TRANSFERENCIA", idempotency_key="inactive-after-read", account=stale,
            )
        self.assertFalse(obligation.pagos.exists())
        self.assertFalse(MovimientoTesoreria.objects.exists())
        self.assertEqual(AsientoContable.objects.count(), entries)
        self.assertEqual(CuentaBancariaEmpresa.objects.get(pk=stale.pk).saldo, stale.saldo)

    def test_adjustment_requires_authority_and_cannot_change_ordinary_payroll(self):
        obligation = self.obligation()
        data = dict(obligation=obligation, date=date(2026, 12, 21), amount="8000", expected="9000",
                    reference="ORD", reason="Solicitud sobre origen no autorizado")
        user = User.objects.create_user("lector-sin-ajuste")
        with self.assertRaises(PermissionDenied):
            adjust_annual_entitlement(context=OperationContext(empresa=self.company, usuario=user, origen="test"), **data)
        with self.assertRaises(ObligacionPagoNomina.DoesNotExist):
            adjust_annual_entitlement(context=self.context, **data)
        self.assertFalse(AsientoContable.objects.filter(origen_tipo="AJUSTE_REGALIA").exists())

    def test_existing_treasury_movement_is_associated_without_duplicate_egress(self):
        obligation = self.obligation()
        movement = MovimientoTesoreria.objects.create(
            empresa=self.company, cuenta=self.bank, tipo="EGRESO", fecha=date(2026, 12, 20),
            monto=Decimal("9000.00"), referencia="BANCO:EXISTENTE",
        )
        from contabilidad.api import contabilizar
        prior = contabilizar(
            context=self.context, origen_tipo="MOVIMIENTO_TESORERIA", origen_id=movement.pk,
            fecha=movement.fecha, moneda=self.currency, concepto="Movimiento ya contabilizado",
            lineas=[
                {"cuenta": CuentaContable.objects.get(plan=self.plan, codigo="2101"), "debito": movement.monto},
                {"cuenta": CuentaContable.objects.get(plan=self.plan, codigo="1101"), "credito": movement.monto},
            ],
        )
        before = MovimientoTesoreria.objects.count()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="9000", date=date(2026, 12, 20),
            method="MOVIMIENTO_EXISTENTE", idempotency_key="existing-1", existing_movement=movement,
        )
        self.assertEqual(MovimientoTesoreria.objects.count(), before)
        self.assertEqual(payment.movimiento_tesoreria_id, movement.pk)
        self.assertEqual(payment.aplicacion_movimiento.origen, "EXISTENTE")
        self.assertEqual(payment.asiento_pago_id, prior.pk)
        obligation.refresh_from_db()
        self.assertTrue(check_internal_consistency(obligation)["cuadra"])
        self.assertFalse(AsientoContable.objects.filter(
            empresa=self.company, origen_tipo="PAGO_NOMINA", origen_id=str(payment.pk)
        ).exists())

    def test_existing_egress_without_prior_entry_does_not_create_accounting(self):
        obligation = self.obligation()
        movement = MovimientoTesoreria.objects.create(
            empresa=self.company, cuenta=self.bank, tipo="EGRESO", fecha=date(2026, 12, 20),
            monto=Decimal("4000.00"), referencia="BANCO:SIN-ASIENTO",
        )
        with self.assertRaisesMessage(ValidationError, "asiento previo"):
            register_payment(
                context=self.context, obligation=obligation, amount="1000", date=movement.fecha,
                method="MOVIMIENTO_EXISTENTE", idempotency_key="without-entry", existing_movement=movement,
            )
        self.assertFalse(PagoNomina.objects.exists())
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)
        self.assertEqual(AsientoContable.objects.count(), 1)

    def test_full_payment_web_form_has_retry_key_and_does_not_duplicate(self):
        obligation = self.obligation()
        self.client.force_login(self.user)
        url = reverse("nomina:pago_crear", args=[obligation.pk])
        response = self.client.get(url)
        key = response.context["form"]["clave_idempotencia"].value()
        self.assertTrue(key)
        self.assertContains(response, self.bank.numero_enmascarado)
        self.assertNotContains(response, "CuentaBancariaEmpresa object")
        self.assertContains(response, f'value="{timezone.localdate().isoformat()}"')
        payload = {"fecha": "2026-12-20", "monto": "9000", "metodo": "TRANSFERENCIA",
                   "clave_idempotencia": key, "cuenta": self.bank.pk}
        response = self.client.post(url, payload)
        self.assertEqual(response.status_code, 302)
        payment = PagoNomina.objects.get()
        self.assertRedirects(self.client.post(url, payload), reverse("nomina:pago_detalle", args=[payment.pk]))
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)
        self.assertEqual(PagoNomina.objects.count(), 1)

    def test_reversal_is_compensatory_idempotent_and_preserves_original(self):
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="reverse-1", account=self.bank,
        )
        original_movement = payment.movimiento_tesoreria_id
        reverse_payment(context=self.context, payment=payment, reason="Transferencia bancaria rechazada")
        reverse_payment(context=self.context, payment=payment, reason="Misma solicitud repetida")
        payment.refresh_from_db()
        obligation.refresh_from_db()
        self.assertEqual(payment.estado, "REVERSADO")
        self.assertTrue(MovimientoTesoreria.objects.filter(pk=original_movement, tipo="EGRESO").exists())
        self.assertEqual(MovimientoTesoreria.objects.filter(referencia=f"REVERSO_EGRESO:PAGO_NOMINA:{payment.pk}").count(), 1)
        self.assertEqual(obligation.importe_pagado, Decimal("0.00"))
        self.assertEqual(HistorialPagoNomina.objects.filter(pago=payment, evento="REVERSADO").count(), 1)
        self.assertEqual(obligation.importe_reversado, Decimal("4000.00"))
        self.assertIsNone(obligation.fecha_ultimo_pago)
        self.assertTrue(check_internal_consistency(obligation)["cuadra"])

    def test_generated_reversed_movement_is_not_fresh_money(self):
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="generated", account=self.bank,
        )
        reverse_payment(context=self.context, payment=payment, reason="Egreso rechazado")
        with self.assertRaisesMessage(ValidationError, "reaplicar"):
            register_payment(
                context=self.context, obligation=obligation, amount="4000", date=payment.fecha,
                method="MOVIMIENTO_EXISTENTE", idempotency_key="reapply",
                existing_movement=payment.movimiento_tesoreria,
            )
        self.assertEqual(PagoNomina.objects.count(), 1)

    def test_closed_period_rolls_back_reversal_including_treasury(self):
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="closed", account=self.bank,
        )
        self.bank.refresh_from_db()
        balance = self.bank.saldo
        PeriodoContable.objects.filter(empresa=self.company, anio=2026, mes=12).update(estado="CERRADO")
        with self.assertRaisesMessage(ValidationError, "período abierto"):
            reverse_payment(context=self.context, payment=payment, reason="No autorizado por cierre")
        self.bank.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.bank.saldo, balance)
        self.assertEqual(payment.estado, "EFECTIVO")
        self.assertEqual(MovimientoTesoreria.objects.count(), 1)

    def test_changed_approved_detail_or_reopened_payroll_cannot_pay(self):
        obligation = self.obligation()
        for field, value, expected in (("estado", "BORRADOR", "aprobada"), ("neto", 9500, "neto aprobado")):
            with self.subTest(field=field):
                self.payroll.estado = "APROBADA"
                self.payroll.save(update_fields=["estado"])
                obj = self.detail if field == "neto" else self.payroll
                setattr(obj, field, value)
                obj.save(update_fields=[field])
                with self.assertRaisesMessage(ValidationError, expected):
                    register_payment(
                        context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
                        method="TRANSFERENCIA", idempotency_key="stale", account=self.bank,
                    )
        self.assertFalse(PagoNomina.objects.exists())

    def test_reconciled_payment_cannot_be_reversed_and_amount_does_not_change_on_read(self):
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="reconciled-1", account=self.bank,
        )
        payment.movimiento_tesoreria.conciliado = True
        payment.movimiento_tesoreria.save(update_fields=("conciliado",))
        with self.assertRaisesMessage(ValidationError, "antes de revertir"):
            reverse_payment(context=self.context, payment=payment, reason="No debe proceder")
        obligation.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(obligation.importe_pagado, Decimal("4000.00"))
        self.assertEqual(payment.estado, "EFECTIVO")

    def test_reconciliation_and_unreconciliation_do_not_change_payment_amounts(self):
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="4000", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="conciliation-1", account=self.bank,
        )
        imported = ImportacionExtractoBancario.objects.create(
            empresa=self.company, cuenta=self.bank, nombre_archivo="extracto-sintetico.csv",
            formato="CSV", huella="a" * 64, estado="CONFIRMADA", mapeo={},
            confirmado_por=self.user, confirmado_en=timezone.now(),
        )
        line = LineaExtractoBancario.objects.create(
            importacion=imported, numero=1, fecha=date(2026, 12, 20),
            descripcion="Pago nómina", referencia="PG-1", monto=Decimal("-4000.00"),
            huella="b" * 64,
        )
        reconciliation = ConciliacionBancaria.objects.create(
            empresa=self.company, cuenta=self.bank, desde=date(2026, 12, 1),
            hasta=date(2026, 12, 31), saldo_banco=self.bank.saldo,
            saldo_libros=self.bank.saldo, estado="BORRADOR",
        )
        reconcile_payment(
            context=self.context, payment=payment, reconciliation=reconciliation,
            statement_line_id=line.pk,
        )
        payment.refresh_from_db()
        self.assertTrue(payment.movimiento_tesoreria.conciliado)
        with self.assertRaisesMessage(ValidationError, "no corresponde"):
            unreconcile_payment(context=self.context, payment=payment, statement_line_id=line.pk + 1,
                                reason="Este pago no corresponde a la línea")
        self.client.force_login(self.user)
        detail_url = reverse("nomina:pago_detalle", args=[payment.pk])
        self.assertContains(self.client.get(detail_url), "Deshacer conciliación")
        self.assertEqual(self.client.get(reverse("nomina:pago_desconciliar", args=[payment.pk])).status_code, 405)
        reconciliation.estado = "CERRADA"
        reconciliation.save(update_fields=["estado"])
        with self.assertRaisesMessage(ValidationError, "cerrada"):
            unreconcile_payment(context=self.context, payment=payment, statement_line_id=line.pk,
                                reason="No se puede reabrir por nómina")
        reconciliation.estado = "BORRADOR"
        reconciliation.save(update_fields=["estado"])
        self.assertRedirects(self.client.post(
            reverse("nomina:pago_desconciliar", args=[payment.pk]),
            {"linea_extracto": line.pk, "motivo": "Corrección sintética del extracto"},
        ), detail_url)
        payment.movimiento_tesoreria.refresh_from_db()
        obligation.refresh_from_db()
        self.assertFalse(payment.movimiento_tesoreria.conciliado)
        self.assertEqual(obligation.importe_pagado, Decimal("4000.00"))
        self.assertEqual(PagoNomina.objects.get(pk=payment.pk).monto, Decimal("4000.00"))

    def test_historical_annual_payment_stays_blocked_on_retry(self):
        annual = RegaliaPascual.objects.create(
            empresa=self.company, empleado=self.employee, anio=2025, monto=Decimal("30000.00"),
            estado="PAGADA", total_reconocido=Decimal("30000.00"), total_pagado=Decimal("0"),
        )
        for _ in range(2):
            obligation = ensure_regalia_obligation(context=self.context, regalia=annual)
            self.assertEqual(obligation.estado, "BLOQUEADA")
            with self.assertRaisesMessage(ValidationError, "Histórico"):
                recognize_obligation(context=self.context, obligation=obligation)
        self.assertFalse(AsientoContable.objects.exists())

    def _annual_cut(self, provision=0, day=1):
        regalia = RegaliaPascual.objects.create(
            empresa=self.company, empleado=self.employee, anio=2026, monto=Decimal("30000.00"),
            estado="PENDIENTE_PAGO", total_base=Decimal("360000.00"),
            duodecima=Decimal("30000.00"), total_reconocido=Decimal("30000.00"),
            aprobado_por=self.user, aprobado_en=timezone.make_aware(datetime(2026, 12, 29, 12)),
        )
        if provision:
            period = PeriodoContable.objects.get(empresa=self.company, anio=2026, mes=12)
            diary = DiarioContable.objects.get(empresa=self.company, codigo="GENERAL")
            expense = CuentaContable.objects.get(empresa=self.company, codigo="5103")
            liability = CuentaContable.objects.get(empresa=self.company, codigo="2104")
            source = AsientoContable.objects.create(
                empresa=self.company, numero="ASI-PROV", periodo=period, diario=diary,
                fecha=date(2026, 12, day), concepto="Provisión regalía", moneda=self.currency,
                estado="CONTABILIZADO", origen_tipo="PROVISION_REGALIA",
                origen_id=f"{self.employee.pk}:2026", clave_idempotencia="provision-regalia-test",
                total_debito=Decimal(provision), total_credito=Decimal(provision), creado_por=self.user,
            )
            LineaAsientoContable.objects.create(
                asiento=source, cuenta=expense, debito=Decimal(provision), credito=0
            )
            LineaAsientoContable.objects.create(
                asiento=source, cuenta=liability, debito=0, credito=Decimal(provision)
            )
        due = ensure_regalia_obligation(context=self.context, regalia=regalia)
        return recognize_obligation(context=self.context, obligation=due)

    def _apply_18(self, due, key, value):
        return register_payment(
            context=self.context, obligation=due, amount=value, date=date(2026, 12, 18),
            method="TRANSFERENCIA", idempotency_key=key, account=self.bank,
        )

    def test_journal_uncovered_invalid_or_reversed_never_authorizes_payment(self):
        due = self._annual_cut()
        from .cortes import cortes_regalia
        with self.assertRaises(ValidationError):
            self._apply_18(due, "rejected-early", "1")
        self.assertEqual([(r["fecha"].day, r["saldo"]) for r in cortes_regalia(due, [])], [(29, 30000)])
        with self.assertRaises(ValidationError):
            register_payment(
                context=self.context, obligation=due, amount=30001, date=date(2026, 12, 29),
                method="TRANSFERENCIA", idempotency_key="insufficient", account=self.bank,
            )
        self.assertFalse(due.pagos.exists())

    def test_no_debt_on_18_without_provision_no_partial_effect(self):
        o = self._annual_cut()
        self.assertEqual(AsientoContable.objects.get(pk=o.asiento_reconocimiento_id).fecha, date(2026, 12, 29))
        with self.assertRaisesMessage(ValidationError, "Saldo contable insuficiente"):
            self._apply_18(o, "no-debt", "1")
        self.assertFalse(o.pagos.exists())
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.saldo, Decimal("100000"))
        self.assertFalse(MovimientoTesoreria.objects.filter(empresa=self.company).exists())

    def test_coverage_waits_for_effective_day_even_if_provision_exists(self):
        due = self._annual_cut(30000, 19)
        self.assertFalse(due.asiento_reconocimiento_id)
        with self.assertRaisesMessage(ValidationError, "Saldo contable insuficiente"):
            self._apply_18(due, "still-early", "1")

    def test_only_provision_available_on_18_then_reversal_and_recognition(self):
        from .cortes import cortes_regalia
        due = self._annual_cut(24000, 18)
        partial = self._apply_18(due, "first", "10000")
        self.assertEqual(partial.pk, self._apply_18(due, "first", "10000").pk)
        with self.assertRaisesMessage(ValidationError, "Saldo contable insuficiente"):
            self._apply_18(due, "not-yet", "20000")
        other = self._apply_18(due, "second", "14000")
        with patch("contabilidad.services.timezone.localdate", return_value=date(2026, 12, 19)):
            returned = reverse_payment(context=self.context, payment=other, reason="Soporte devolución parcial")
        self.assertEqual(returned.movimiento_reverso.fecha, date(2026, 12, 19))
        with self.assertRaisesMessage(ValidationError, "Saldo contable insuficiente"):
            self._apply_18(due, "no-reuse", "1")
        due.refresh_from_db()
        cuts = cortes_regalia(due, [date(2026, 12, i) for i in (17, 18, 19, 28, 29)])
        self.assertEqual([x["saldo"] for x in cuts], [0, 0, 14000, 14000, 20000])
        self.assertEqual(cuts[-1]["reconocido"], 30000)
        self.assertEqual(cuts[-1]["aplicado"], 10000)

    def test_regalia_partial_full_payment_and_reversal(self):
        regalia = RegaliaPascual.objects.create(
            empresa=self.company, empleado=self.employee, anio=2026, monto=Decimal("30000.00"),
            estado="PENDIENTE_PAGO", total_base=Decimal("360000.00"),
            duodecima=Decimal("30000.00"), total_reconocido=Decimal("30000.00"),
            aprobado_por=self.user, aprobado_en=timezone.make_aware(datetime(2026, 12, 15, 12)),
        )
        obligation = ensure_regalia_obligation(context=self.context, regalia=regalia)
        recognize_obligation(context=self.context, obligation=obligation)
        register_payment(
            context=self.context, obligation=obligation, amount="10000", date=date(2026, 12, 20),
            method="EFECTIVO", idempotency_key="regalia-1", cash=self.cash,
        )
        final = register_payment(
            context=self.context, obligation=obligation, amount="20000", date=date(2026, 12, 21),
            method="TRANSFERENCIA", idempotency_key="regalia-2", account=self.bank,
        )
        regalia.refresh_from_db()
        self.assertEqual((regalia.estado, regalia.total_pagado), ("PAGADA", Decimal("30000.00")))
        entry = AsientoContable.objects.get(pk=final.asiento_pago_id)
        self.assertEqual(entry.origen_tipo, "PAGO_REGALIA")
        self.assertEqual(entry.lineas.get(debito__gt=0).cuenta.codigo, "2104")
        reverse_payment(context=self.context, payment=final, reason="Reversión documentada de prueba")
        entry.refresh_from_db()
        self.assertEqual(entry.estado, "REVERSADO")
        regalia.refresh_from_db()
        self.assertEqual((regalia.estado, regalia.total_pagado), ("PENDIENTE_PAGO", Decimal("10000.00")))
        obligation.refresh_from_db()
        self.assertEqual(obligation.saldo_pendiente, Decimal("20000"))
        self.assertEqual(obligation.importe_reversado, Decimal("20000"))
        self.assertEqual(obligation.fecha_ultimo_pago, date(2026, 12, 20))
        self.assertTrue(check_internal_consistency(obligation)["cuadra"])

    def test_regalia_adjusted_below_paid_is_visible_as_excess_not_new_debt(self):
        regalia = RegaliaPascual.objects.create(
            empresa=self.company, empleado=self.employee, anio=2026, monto=Decimal("30000.00"),
            estado="PENDIENTE_PAGO", total_base=Decimal("360000.00"), duodecima=Decimal("30000.00"),
            total_reconocido=Decimal("30000.00"),
            aprobado_por=self.user, aprobado_en=timezone.make_aware(datetime(2026, 12, 15, 12)),
        )
        obligation = ensure_regalia_obligation(context=self.context, regalia=regalia)
        recognize_obligation(context=self.context, obligation=obligation)
        original = register_payment(
            context=self.context, obligation=obligation, amount="30000", date=date(2026, 12, 20),
            method="EFECTIVO", idempotency_key="regalia-pagada", cash=self.cash,
        )
        self.client.force_login(self.user)
        url = reverse("nomina:regalia_ajustar", args=[regalia.pk])
        self.assertContains(self.client.get(reverse("nomina:regalia_detalle", args=[regalia.pk])), url)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {
            "importe": "25000", "importe_anterior": "30000", "referencia": "RECT-2026",
            "fecha": "2026-12-21", "motivo": "Rectificación documentada",
        }).status_code, 302)
        self.assertEqual(AsientoContable.objects.filter(origen_tipo="AJUSTE_REGALIA").count(), 1)
        data = dict(context=self.context, obligation=obligation, date=date(2026, 12, 21),
                    amount="25000", expected="30000", reference="RECT-2026", reason="Rectificación documentada")
        adjust_annual_entitlement(**data)
        adjust_annual_entitlement(**data)
        with self.assertRaises(ValidationError):
            adjust_annual_entitlement(**{**data, "amount": "26000"})
        with self.assertRaises(ValidationError):
            adjust_annual_entitlement(**{**data, "reference": "OTRA"})
        entry = AsientoContable.objects.get(origen_tipo="AJUSTE_REGALIA")
        self.assertEqual(entry.total_debito, Decimal("5000"))
        self.assertEqual(entry.lineas.get(debito__gt=0).cuenta.codigo, "2104")
        regalia.refresh_from_db()
        self.assertEqual(regalia.total_reconocido, Decimal("30000"))
        self.assertEqual(regalia.pendiente_pago, 0)
        from nomina.documents import regalia_pdf
        with patch("nomina.documents._build_pdf", side_effect=lambda title, org, body: body):
            body = " ".join(p.getPlainText() for p in regalia_pdf(regalia) if hasattr(p, "getPlainText"))
            self.assertIn("Derecho vigente: RD$ 25,000.00", body)
            self.assertIn("Exceso por revisar: RD$ 5,000.00", body)
            self.assertIn("RD$ 30,000.00", body)
        ensure_regalia_obligation(context=self.context, regalia=regalia)
        obligation.refresh_from_db()
        self.assertEqual(obligation.estado, "EXCESO")
        self.assertEqual(obligation.saldo_pendiente, Decimal("-5000.00"))
        self.assertIn("exceden", obligation.incidencia)
        self.assertEqual(obligation.pagos.get().pk, original.pk)
        self.assertEqual(obligation.fecha_ultimo_pago, date(2026, 12, 20))
        self.assertEqual(obligation.snapshot["total_reconocido"], "30000.00")
        adjust_annual_entitlement(**{**data, "expected": "25000", "amount": "32000", "reference": "RECT-2"})
        regalia.refresh_from_db()
        self.assertEqual(regalia.pendiente_pago, Decimal("2000"))
        register_payment(
            context=self.context, obligation=obligation, amount="2000", date=date(2026, 12, 22),
            method="EFECTIVO", idempotency_key="diferencia", cash=self.cash,
        )
        obligation.refresh_from_db()
        self.assertEqual(obligation.saldo_pendiente, 0)

    def test_regalia_existing_provision_only_recognizes_the_difference(self):
        regalia = RegaliaPascual.objects.create(
            empresa=self.company, empleado=self.employee, anio=2026, monto=Decimal("30000.00"),
            estado="PENDIENTE_PAGO", total_base=Decimal("360000.00"),
            duodecima=Decimal("30000.00"), total_reconocido=Decimal("30000.00"),
            aprobado_por=self.user, aprobado_en=timezone.make_aware(datetime(2026, 12, 15, 12)),
        )
        period = PeriodoContable.objects.get(empresa=self.company, anio=2026, mes=12)
        diary = DiarioContable.objects.get(empresa=self.company, codigo="GENERAL")
        expense = CuentaContable.objects.get(empresa=self.company, codigo="5103")
        liability = CuentaContable.objects.get(empresa=self.company, codigo="2104")
        provision = AsientoContable.objects.create(
            empresa=self.company, numero="ASI-PROV", periodo=period, diario=diary,
            fecha=date(2026, 12, 1), concepto="Provisión regalía", moneda=self.currency,
            estado="CONTABILIZADO", origen_tipo="PROVISION_REGALIA",
            origen_id=f"{self.employee.pk}:2026", clave_idempotencia="provision-regalia-test",
            total_debito=Decimal("24000.00"), total_credito=Decimal("24000.00"), creado_por=self.user,
        )
        LineaAsientoContable.objects.create(
            asiento=provision, cuenta=expense, debito=Decimal("24000.00"), credito=0
        )
        LineaAsientoContable.objects.create(
            asiento=provision, cuenta=liability, debito=0, credito=Decimal("24000.00")
        )
        obligation = ensure_regalia_obligation(context=self.context, regalia=regalia)
        recognize_obligation(context=self.context, obligation=obligation)
        obligation.refresh_from_db()
        entry = AsientoContable.objects.get(pk=obligation.asiento_reconocimiento_id)
        self.assertEqual(obligation.provision_reconocida, Decimal("24000.00"))
        self.assertEqual(obligation.diferencia_reconocida, Decimal("6000.00"))
        self.assertEqual(entry.total_debito, Decimal("6000.00"))

    def test_payroll_and_regalia_origins_remain_distinct_even_with_numeric_ids(self):
        payroll_obligation = self.obligation()
        regalia = RegaliaPascual.objects.create(
            pk=self.detail.pk,
            empresa=self.company, empleado=self.employee, anio=2026, monto=Decimal("30000.00"),
            estado="PENDIENTE_PAGO", total_base=Decimal("360000.00"),
            duodecima=Decimal("30000.00"), total_reconocido=Decimal("30000.00"),
            aprobado_por=self.user, aprobado_en=timezone.make_aware(datetime(2026, 12, 15, 12)),
        )
        regalia_obligation = ensure_regalia_obligation(context=self.context, regalia=regalia)
        self.assertEqual(self.detail.pk, regalia.pk)
        self.assertEqual(payroll_obligation.origen_tipo, "NOMINA")
        self.assertEqual(regalia_obligation.origen_tipo, "REGALIA")
        self.assertEqual(payroll_obligation.detalle_nomina_id, self.detail.pk)
        self.assertEqual(regalia_obligation.regalia_id, regalia.pk)
        self.assertNotEqual(payroll_obligation.pk, regalia_obligation.pk)

    def test_closed_payroll_is_not_paid_and_legacy_paid_is_blocked(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("nomina:estado", args=[self.payroll.pk]), {"estado": "CERRADA"})
        self.assertEqual(response.status_code, 302)
        self.payroll.refresh_from_db()
        self.assertEqual(self.payroll.estado, "CERRADA")
        self.assertFalse(ObligacionPagoNomina.objects.filter(detalle_nomina=self.detail).exists())
        self.payroll.estado = "PAGADA"
        self.payroll.save(update_fields=("estado",))
        obligation = ensure_payroll_obligation(context=self.context, detail=self.detail)
        self.assertEqual(obligation.estado, "BLOQUEADA")
        with self.assertRaisesMessage(ValidationError, "Histórico marcado pagado"):
            register_payment(
                context=self.context, obligation=obligation, amount="1", date=date(2026, 12, 20),
                method="TRANSFERENCIA", idempotency_key="legacy", account=self.bank,
            )

    def test_zero_net_has_no_artificial_disbursement_and_negative_net_is_blocked(self):
        self.detail.neto = Decimal("0.00")
        self.detail.deducciones = self.detail.ingresos
        self.detail.save(update_fields=("neto", "deducciones"))
        obligation = ensure_payroll_obligation(context=self.context, detail=self.detail)
        self.assertEqual(obligation.estado, "SIN_DESEMBOLSO")
        self.assertEqual(obligation.importe_reconocido, Decimal("0.00"))
        self.assertFalse(PagoNomina.objects.filter(obligacion=obligation).exists())
        with self.assertRaisesMessage(ValidationError, "positivo"):
            register_payment(
                context=self.context, obligation=obligation, amount="0", date=date(2026, 12, 20),
                method="TRANSFERENCIA", idempotency_key="zero-pay", account=self.bank,
            )
        obligation.delete()
        self.detail.neto = Decimal("-1.00")
        self.detail.deducciones = Decimal("10001.00")
        self.detail.save(update_fields=("neto", "deducciones"))
        with self.assertRaisesMessage(ValidationError, "negativo"):
            ensure_payroll_obligation(context=self.context, detail=self.detail)

    def test_gets_do_not_create_financial_records_and_cross_tenant_is_hidden(self):
        self.client.force_login(self.user)
        before = (ObligacionPagoNomina.objects.count(), PagoNomina.objects.count(), MovimientoTesoreria.objects.count())
        self.assertEqual(
            self.client.get(reverse("nomina:empleado_detalle", args=[self.payroll.pk, self.detail.pk])).status_code,
            200,
        )
        self.assertEqual(
            (ObligacionPagoNomina.objects.count(), PagoNomina.objects.count(), MovimientoTesoreria.objects.count()),
            before,
        )
        other_user = User.objects.create_user("other-company", password="test")
        other = Empresa.objects.create(usuario=other_user, nombre="Otro tenant", rnc="101070099", modulo_nomina=True)
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="private-tenant", account=self.bank,
        )
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(reverse("nomina:pago_detalle", args=[payment.pk])).status_code, 403)
        self.assertEqual(other.pk, other_user.empresa_principal.pk)

    def test_service_permissions_and_foreign_treasury_source_are_enforced(self):
        ordinary = User.objects.create_user("payroll-no-permission", password="test")
        with self.assertRaises(PermissionDenied):
            ensure_payroll_obligation(
                context=OperationContext(empresa=self.company, usuario=ordinary), detail=self.detail
            )
        obligation = self.obligation()
        other_user = User.objects.create_user("foreign-bank-owner", password="test")
        other = Empresa.objects.create(usuario=other_user, nombre="Banco extranjero", rnc="101070098")
        foreign_currency = MonedaEmpresa.objects.create(
            empresa=other, moneda=self.currency.moneda, activa=True, es_base=True
        )
        foreign_bank = CuentaBancariaEmpresa.objects.create(
            empresa=other, banco="Otro", numero_enmascarado="***9999", moneda=foreign_currency,
            saldo=Decimal("10000.00"), activa=True,
        )
        with self.assertRaisesMessage(ValidationError, "no pertenece"):
            register_payment(
                context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
                method="TRANSFERENCIA", idempotency_key="foreign-bank", account=foreign_bank,
            )

    def test_frozen_reports_are_private_and_must_be_intact(self):
        self.client.force_login(self.user)
        regalia = self._annual_cut().regalia
        for kind, item in (("resumen", self.payroll), ("regalia", regalia)):
            with self.subTest(source=kind), TemporaryDirectory() as files, override_settings(MEDIA_ROOT=files):
                url = reverse(f"nomina:{kind}_archivar", args=[item.pk])
                self.assertEqual(self.client.get(url).status_code, 405)
                response = self.client.post(url, {"version": 0})
                self.assertEqual(response.status_code, 302)
                self.assertIn("/version/", response.url)
                stored = self.client.get(response.url)
                self.assertEqual(stored.status_code, 200)
                self.assertTrue(stored.content.startswith(b"%PDF"))
                self.assertIn("no-store", stored["Cache-Control"])
                from .informes_privados import historial_informes
                doc = historial_informes(item).get()
                self.assertFalse(Documento.sin_comprobantes_nomina().filter(pk=doc.pk).exists())
                self.client.post(url, {"version": 0})
                self.assertEqual(historial_informes(item).count(), 1)
                self.assertEqual(stored.content, self.client.get(response.url).content)
                Path(doc.archivo.path).write_bytes(b"alteracion sintetica")
                self.assertEqual(self.client.get(response.url).status_code, 404)

    def test_private_documents_are_immutable_and_generated_separately(self):
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="document-1", account=self.bank,
        )
        with TemporaryDirectory() as media:
            with override_settings(MEDIA_ROOT=media):
                document = generate_payment_document(context=self.context, payment=payment)
                again = generate_payment_document(context=self.context, payment=payment)
                self.assertEqual(document.pk, again.pk)
                stored = Path(document.archivo.path).read_bytes()
                self.assertEqual(payment.documento_hash or PagoNomina.objects.get(pk=payment.pk).documento_hash, __import__("hashlib").sha256(stored).hexdigest())
                receipt = archive_approved_payslip(context=self.context, detail=self.detail)
                same_receipt = archive_approved_payslip(context=self.context, detail=self.detail)
                self.assertEqual(receipt.pk, same_receipt.pk)
                self.assertEqual(ReciboNomina.objects.filter(detalle=self.detail).count(), 1)
                self.assertEqual(Documento.objects.filter(pk=document.pk, confidencial=True).count(), 1)
                self.client.force_login(self.user)
                for name in ("detalle", "descargar"):
                    self.assertEqual(self.client.get(reverse("documentos:" + name, args=[document.pk])).status_code, 404)
                response = self.client.get(reverse("nomina:pago_documento", args=[payment.pk]))
                try:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(b"".join(response.streaming_content), stored)
                finally:
                    # El cliente de Django ya cierra FileResponse al agotar streaming_content.
                    # No reenviar request_finished dentro de la transacción del TestCase.
                    if not response.closed:
                        response.close()
                self.assertEqual(self.client.get(document.archivo.url).status_code, 404)
                self.assertEqual(self.client.post(reverse("documentos:anular", args=[document.pk])).status_code, 404)
                document.refresh_from_db()
                self.assertEqual(document.estado, "ACTIVO")

    def test_document_failure_is_retryable_without_duplicate_financial_effects(self):
        obligation = self.obligation()
        payment = register_payment(
            context=self.context, obligation=obligation, amount="100", date=date(2026, 12, 20),
            method="TRANSFERENCIA", idempotency_key="document-retry", account=self.bank,
        )
        with TemporaryDirectory() as media:
            with override_settings(MEDIA_ROOT=media):
                with patch("nomina.payment_services.payment_receipt_pdf", side_effect=RuntimeError("PDF sintético")):
                    with self.assertRaisesMessage(RuntimeError, "PDF sintético"):
                        generate_payment_document(context=self.context, payment=payment)
                self.assertEqual(PagoNomina.objects.filter(obligacion=obligation).count(), 1)
                self.assertEqual(MovimientoTesoreria.objects.filter(
                    referencia=f"PAGO_NOMINA:{payment.pk}"
                ).count(), 1)
                document = generate_payment_document(context=self.context, payment=payment)
                self.assertTrue(document.archivo)
                self.assertEqual(PagoNomina.objects.filter(obligacion=obligation).count(), 1)
