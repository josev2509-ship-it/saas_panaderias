from io import BytesIO
from decimal import Decimal
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from django.utils import timezone

from .models import PlantillaDocumentoRRHH
from .loan_services import loan_totals


def _money(value):
    return f"RD$ {value:,.2f}"


def _template(empresa, kind):
    return PlantillaDocumentoRRHH.objects.filter(empresa=empresa, tipo=kind, activo=True).first()


class _NumberedCanvas(canvas.Canvas):
    """Adds stable Page X of Y numbering after ReportLab knows the final count."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.setFont("Helvetica", 8)
            self.setFillColor(colors.HexColor("#526079"))
            self.drawRightString(self._pagesize[0] - 14 * mm, 7 * mm, f"Página {self._pageNumber} de {total}")
            canvas.Canvas.showPage(self)
        canvas.Canvas.save(self)


def _build_pdf(title, empresa, story, *, landscape_page=False):
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=landscape(A4) if landscape_page else A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm, bottomMargin=12 * mm, title=title)
    styles = getSampleStyleSheet()
    company_line = f"RNC: {empresa.rnc or '—'}"
    if getattr(empresa, "direccion", ""):
        company_line += f" · {empresa.direccion}"
    header = [Paragraph(f"<b>{empresa.nombre}</b>", styles["Title"]), Paragraph(company_line, styles["Normal"]), Paragraph(title, styles["Heading2"]), Spacer(1, 5 * mm)]
    doc.build(header + story, canvasmaker=_NumberedCanvas)
    return output.getvalue()


def _styled_table(rows, widths=None, font_size=8):
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#17365d")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), font_size),
        ("GRID", (0, 0), (-1, -1), .35, colors.HexColor("#b8c2cc")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f7fb")]),
    ]))
    return table


def payslip_pdf(detail):
    employee, period = detail.snapshot["employee"], detail.snapshot["period"]
    template = _template(detail.nomina.empresa, "VOLANTE")
    styles = getSampleStyleSheet()
    income_rows = [["Ingresos", "Monto"], ["Salario", _money(detail.salario_periodo)], ["Horas extra", _money(detail.horas_extra)], ["Otros ingresos", _money(detail.otros_ingresos)], ["Total bruto", _money(detail.ingresos)]]
    deduction_rows = [["Deducciones empleado", "Monto"], ["AFP/SVDS", _money(detail.afp_empleado)], ["SFS", _money(detail.sfs_empleado)], ["ISR", _money(detail.isr)], ["Otros descuentos", _money(detail.otros_descuentos)], ["Total deducciones", _money(detail.deducciones)]]
    loan_notes = []
    for line in detail.lineas.filter(snapshot__fuente="prestamo"):
        s = line.snapshot
        loan_notes.append(Paragraph(f"Préstamo empleado · Cuota {s.get('numero')}/{s.get('total')} &nbsp;&nbsp; <b>{_money(line.monto)}</b><br/>Saldo pendiente después de esta cuota: {_money(Decimal(s.get('saldo_posterior', '0')))}", styles["Normal"]))
    salario_origen = Decimal(employee.get("salario_origen") or employee.get("salario_mensual") or 0)
    frecuencia_origen = employee.get("frecuencia_salario") or "No identificada"
    frecuencia_pago = employee.get("frecuencia_pago") or "No identificada"
    identidad_quincena = f" · Quincena {period.get('quincena')}" if period.get("quincena") else ""
    etiqueta_salario_periodo = "Salario ordinario de esta quincena" if period.get("quincena") else "Salario ordinario del período"
    pago_previsto = period.get("fecha_pago_prevista") or "No configurado"
    story = [Paragraph(template.encabezado, styles["Normal"]) if template and template.encabezado else Spacer(1, 1), Paragraph(f"Nómina: {detail.nomina.numero} · Período: {period['desde']} a {period['hasta']}{identidad_quincena}", styles["Normal"]), Paragraph(f"Empleado: {employee['nombre']} · Código: {employee['codigo']} · Cédula: {employee['identificacion']}", styles["Normal"]), Paragraph(f"Puesto: {employee['puesto']} · Ingreso: {employee['fecha_ingreso']} · Salario de origen: {_money(salario_origen)} ({frecuencia_origen}) · Pago: {frecuencia_pago}", styles["Normal"]), Paragraph(f"{etiqueta_salario_periodo}: {_money(detail.salario_periodo)} · Pago previsto: {pago_previsto}", styles["Normal"]), Spacer(1, 4 * mm), _styled_table(income_rows, [110 * mm, 55 * mm]), Spacer(1, 4 * mm), _styled_table(deduction_rows, [110 * mm, 55 * mm]), Spacer(1, 3 * mm)] + loan_notes + [Spacer(1, 5 * mm), Paragraph(f"Aportes patronales: {_money(detail.aportes)}", styles["Normal"]), Paragraph(f"<b>NETO A PAGAR: {_money(detail.neto)}</b>", styles["Heading2"]), Paragraph("Volante de cálculo · formato v2 · No acredita un desembolso.", styles["Normal"]), Paragraph((template.pie if template else "") or "Documento privado generado desde el snapshot histórico de la nómina.", styles["Normal"])]
    return _build_pdf("Volante de pago", detail.nomina.empresa, story)


def payment_receipt_pdf(payment):
    """Builds the private, immutable receipt from the payment snapshot."""
    styles = getSampleStyleSheet()
    obligation = payment.obligacion
    event = payment.historial.filter(evento="REGISTRADO").order_by("pk").first()
    recorded = event.datos if event else {}
    employee = obligation.empleado
    origin = obligation.snapshot
    source_label = (
        f"Nómina {origin.get('numero', '—')}"
        if obligation.origen_tipo == "NOMINA"
        else f"Regalía pascual {origin.get('anio', '—')}"
    )
    rows = [
        ["Dato", "Valor"],
        ["Empleado", f"{employee.codigo} · {employee.nombres} {employee.apellidos}"],
        ["Origen", source_label],
        ["Fecha efectiva", payment.fecha.strftime("%d/%m/%Y")],
        ["Método", payment.get_metodo_display()],
        ["Referencia", payment.referencia or "—"],
        ["Movimiento de tesorería", str(payment.movimiento_tesoreria_id or "—")],
        ["Importe pagado", _money(payment.monto)],
        ["Estado al emitir el recibo", payment.get_estado_display()],
    ]
    fiscal = recorded.get("fiscal")
    if fiscal:
        rows.extend([["Hecho fiscal", fiscal["periodo_isr"]],
                     ["Exento identificado", _money(Decimal(fiscal["exento"]))],
                     ["Base adicional", _money(Decimal(fiscal["base_adicional"]))],
                     ["ISR adicional (no efectivo)", _money(Decimal(fiscal["retencion_documentada"]))]])
    period = origin.get("periodo") or {}
    if period.get("desde") and period.get("hasta"):
        rows.insert(3, ["Período", f"{period['desde']} a {period['hasta']}"])
    if "saldo_despues" in recorded and "reconocido" in recorded:
        # Una primera impresión puede solicitarse después de otro abono.
        pending = Decimal(recorded["saldo_despues"])
        rows.extend([
            ["Importe reconocido entonces", _money(Decimal(recorded["reconocido"]))],
            ["Aplicación", "Parcial" if pending else "Completa"],
            ["Saldo tras este pago", _money(pending)],
        ])
    else:
        rows.append(["Saldo tras este pago", "Sin captura histórica; consultar el auxiliar."])
    rows.append(["Versión del formato", "2"])
    story = [
        Paragraph("Documento privado. No es un comprobante fiscal.", styles["Normal"]),
        Paragraph(
            "Este comprobante acredita únicamente el pago registrado y no sustituye el volante "
            "de nómina ni el cálculo anual de regalía.",
            styles["Normal"],
        ),
        Spacer(1, 4 * mm),
        _styled_table(rows, [55 * mm, 110 * mm]),
        Spacer(1, 14 * mm),
        Paragraph("Firma del empleado: ____________________________________", styles["Normal"]),
        Spacer(1, 8 * mm),
        Paragraph("Autorizado por: _________________________________________", styles["Normal"]),
    ]
    return _build_pdf(f"Comprobante privado de pago #{payment.pk}", payment.empresa, story)


def payroll_pdf(payroll):
    styles = getSampleStyleSheet()
    rows = [["Empleado", "Bruto", "AFP", "SFS", "ISR", "Otros desc.", "Neto"]]
    for detail in payroll.detalles.select_related("empleado").order_by("empleado__apellidos"):
        rows.append([f"{detail.empleado.codigo} · {detail.empleado.nombres} {detail.empleado.apellidos}", _money(detail.ingresos), _money(detail.afp_empleado), _money(detail.sfs_empleado), _money(detail.isr), _money(detail.otros_descuentos), _money(detail.neto)])
    rows.append(["TOTALES", _money(payroll.total_ingresos), _money(payroll.total_afp), _money(payroll.total_sfs), _money(payroll.total_isr), _money(payroll.total_otros_descuentos), _money(payroll.total_neto)])
    details = list(payroll.detalles.select_related("empleado").order_by("empleado__apellidos"))
    story = [Paragraph(f"Referencia: {payroll.numero} · Estado: {payroll.estado}", styles["Normal"]), Paragraph(f"Período: {payroll.periodo.desde} a {payroll.periodo.hasta} · Ref. N-{payroll.pk} · Formato 2 · No acredita pago", styles["Normal"]), Spacer(1, 4 * mm), _styled_table(rows, font_size=7)]
    incomes = [["Empleado", "Horas extra", "Otros ingresos", "Total adicional"]] + [[f"{d.empleado.codigo} · {d.empleado.nombres} {d.empleado.apellidos}", _money(d.horas_extra), _money(d.otros_ingresos), _money(d.horas_extra+d.otros_ingresos)] for d in details if d.horas_extra or d.otros_ingresos]
    if len(incomes) > 1:
        story += [PageBreak(), Paragraph("OTROS INGRESOS", styles["Heading2"]), _styled_table(incomes)]
    discounts = [["Empleado", "Otros descuentos", "AFP", "SFS", "ISR"]] + [[f"{d.empleado.codigo} · {d.empleado.nombres} {d.empleado.apellidos}", _money(d.otros_descuentos), _money(d.afp_empleado), _money(d.sfs_empleado), _money(d.isr)] for d in details if d.otros_descuentos]
    if len(discounts) > 1:
        story += [PageBreak(), Paragraph("OTROS DESCUENTOS", styles["Heading2"]), _styled_table(discounts)]
    obligations = [["RESUMEN DE OBLIGACIONES", "Monto"], ["AFP trabajadores", _money(payroll.total_afp)], ["SFS trabajadores", _money(payroll.total_sfs)], ["ISR", _money(payroll.total_isr)], ["Aportes patronales TSS/INFOTEP", _money(payroll.total_aportes_patronales)], ["Neto a pagar", _money(payroll.total_neto)], ["Costo total empresa", _money(payroll.total_ingresos + payroll.total_aportes_patronales)]]
    story += [PageBreak(), Paragraph("RESUMEN DE OBLIGACIONES", styles["Heading2"]), _styled_table(obligations, [105 * mm, 55 * mm])]
    return _build_pdf("Resumen consolidado de nómina", payroll.empresa, story, landscape_page=True)


def regalia_pdf(regalia):
    styles = getSampleStyleSheet()
    employee = regalia.empleado
    rows = [["Fuente", "Cobertura", "Importe elegible"]]
    for source in regalia.fuentes_detalle.order_by("cobertura_desde", "pk"):
        rows.append([
            source.get_tipo_display(),
            f"{source.cobertura_desde:%d/%m/%Y} – {source.cobertura_hasta:%d/%m/%Y}",
            _money(source.importe_elegible),
        ])
    if len(rows) == 1:
        rows.append(["Sin fuentes registradas", "—", _money(Decimal("0"))])
    story = [
        Paragraph(
            f"Empleado: <b>{employee.nombres} {employee.apellidos}</b> · Código: {employee.codigo}",
            styles["Normal"],
        ),
        Paragraph(
            f"Ejercicio: {regalia.anio} · Estado: {regalia.get_estado_display()} · Regla: {regalia.regla_version}",
            styles["Normal"],
        ),
        Spacer(1, 4 * mm),
        _styled_table(rows, [52 * mm, 70 * mm, 45 * mm]),
        Spacer(1, 5 * mm),
        Paragraph(f"Base devengada comprobada: {_money(regalia.base_devengada)}", styles["Normal"]),
        Paragraph(f"Acumulado inicial documentado: {_money(regalia.base_inicial)}", styles["Normal"]),
        Paragraph(f"Proyección pendiente de confirmar: {_money(regalia.base_proyectada)}", styles["Normal"]),
        Paragraph(f"Base anual total: <b>{_money(regalia.total_base)}</b>", styles["Normal"]),
        Paragraph(f"Duodécima parte: <b>{_money(regalia.duodecima)}</b>", styles["Heading3"]),
        Paragraph(f"Mejora acordada separada: {_money(regalia.mejora_acordada)}", styles["Normal"]),
        Paragraph(f"Cálculo aprobado sin ajustes: <b>{_money(regalia.total_reconocido)}</b>", styles["Normal"]),
        Spacer(1, 4 * mm),
        Paragraph(
            "Este documento registra el cálculo anual. No acredita por sí mismo un desembolso, una conciliación bancaria ni una transmisión fiscal.",
            styles["Normal"],
        ),
    ]
    obligation = getattr(regalia, "obligacion_pago", None)
    if obligation and (obligation.empresa_id != regalia.empresa_id or obligation.empleado_id != employee.pk):
        raise ValueError("La obligación no pertenece al titular de la regalía.")
    recognized = obligation.importe_reconocido if obligation else regalia.total_reconocido
    paid = obligation.importe_pagado if obligation else regalia.total_pagado
    difference = recognized - paid
    story.extend([
        Paragraph(f"Referencia R-{regalia.pk} · Formato 2 · Informe de cálculo, no acredita pago",
                  styles["Normal"]),
        Paragraph(f"Derecho vigente: <b>{_money(recognized)}</b>", styles["Heading2"]),
        Paragraph(f"Pagado registrado: {_money(paid)} · Pendiente: {_money(max(difference, 0))}", styles["Normal"]),
    ])
    if obligation and obligation.reconocida_en:
        from .cortes import cortes_regalia
        from django.core.exceptions import ValidationError
        try:
            alerts = [item for item in cortes_regalia(obligation, []) if item["saldo"] < 0]
        except ValidationError:
            story.append(Paragraph("Debe cotejar los asientos antes de certificar los pagos.", styles["Heading3"]))
        else:
            if alerts:
                story.append(Paragraph("Cobertura histórica insuficiente desde "
                                       f"{alerts[0]['fecha']:%d/%m/%Y}. Consulte los cortes documentados.",
                                       styles["Heading3"]))
    if difference < 0:
        story.append(Paragraph(f"Exceso por revisar: <b>{_money(-difference)}</b>. No genera una deuda automática.", styles["Normal"]))
    if regalia.requiere_revision:
        story.insert(3, Paragraph(f"REQUIERE REVISIÓN: {regalia.motivo_revision}", styles["Heading3"]))
    return _build_pdf(f"Regalía pascual {regalia.anio}", regalia.empresa, story)


def payslips_zip(payroll):
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for detail in payroll.detalles.select_related("empleado"):
            archive.writestr(f"{detail.empleado.codigo}-{payroll.numero}.pdf", payslip_pdf(detail))
    return output.getvalue()


def payroll_xlsx(payroll):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Nómina RD"
    sheet.append(["Código", "Cédula", "Empleado", "Cargo", "Fecha ingreso", "Salario período", "Horas extra", "Otros ingresos", "Bruto", "AFP trabajador", "SFS trabajador", "ISR", "Otros descuentos", "SFS empleador", "SVDS empleador", "SRL", "INFOTEP", "Total descuentos", "Neto período", "Costo patronal"])
    for d in payroll.detalles.select_related("empleado__puesto"):
        e = d.empleado
        sheet.append([e.codigo, e.identificacion, f"{e.nombres} {e.apellidos}", e.puesto.nombre, e.fecha_ingreso, d.salario_periodo, d.horas_extra, d.otros_ingresos, d.ingresos, d.afp_empleado, d.sfs_empleado, d.isr, d.otros_descuentos, d.sfs_empleador, d.svds_empleador, d.srl_empleador, d.infotep_empleador, d.deducciones, d.neto, d.aportes])
    sheet.freeze_panes = "A2"
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = min(max(len(str(c.value or "")) for c in column) + 2, 30)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def settlement_pdf(settlement, *, letter=False):
    styles = getSampleStyleSheet()
    employee = settlement.snapshot["employee"]
    title = "Carta de liquidación" if letter else "Cálculo de Prestaciones Laborales y Derechos Adquiridos"
    template = _template(settlement.empresa, "LIQUIDACION" if letter else "PRESTACIONES")
    if letter:
        # No certificar condiciones que el cálculo no acredita. Compatibilidad
        # de consulta; la carta final se prepara en el centro documental.
        from rrhh.emision_gh import informativo
        return informativo(settlement.empresa, "LIQUIDACION",
                           "Seleccione el cálculo en Gestión Humana y compruebe su conciliación.").content
    else:
        rows = [["Concepto", "Días", "Base", "Fórmula", "Monto", "Referencia"]]
        for item in settlement.prestaciones.all():
            rows.append([item.tipo, str(item.dias), _money(item.base), item.formula, _money(item.monto), item.referencia_legal])
        rows.append(["TOTAL", "", "", "", _money(settlement.total), ""])
        story = [Paragraph(f"Empleado: {employee['nombre']} · Cédula: {employee['identificacion']} · Código: {employee['codigo']}", styles["Normal"]), Paragraph(f"Ingreso: {employee['fecha_ingreso']} · Salida: {settlement.fecha_salida} · Tipo: {settlement.tipo_terminacion}", styles["Normal"]), Paragraph(f"Salario promedio: {_money(settlement.salario_promedio)} · Salario diario: {_money(settlement.salario_diario)}", styles["Normal"]), Spacer(1, 4 * mm), _styled_table(rows, font_size=7), Spacer(1, 4 * mm), Paragraph(settlement.motivo_revision or "Cálculo automático sujeto a verificación de la información registrada.", styles["Normal"])]
    return _build_pdf(title, settlement.empresa, story, landscape_page=not letter)


def loan_statement_pdf(loan):
    styles = getSampleStyleSheet()
    totals = loan_totals(loan)
    rows = [["Nómina", "Fecha", "Cuota", "Monto", "Saldo resultante"]]
    for item in loan.cuotas_detalle.filter(estado="APLICADA").select_related("nomina").order_by("numero"):
        rows.append([item.nomina.numero, str(item.fecha or "—"), f"{item.numero}/{loan.cuotas}", _money(item.monto), _money(item.saldo_posterior)])
    if len(rows) == 1:
        rows.append(["—", "—", "Sin cuotas aplicadas", _money(0), _money(loan.saldo)])
    story = [Paragraph(f"Empleado: <b>{loan.empleado.nombres} {loan.empleado.apellidos}</b> · Código {loan.empleado.codigo}", styles["Normal"]),
             Paragraph(f"Préstamo: {loan.codigo} · Monto original: {_money(loan.principal)} · Cuota: {_money(loan.monto_cuota)}", styles["Normal"]),
             Paragraph(f"Cuotas pagadas: {totals['cuotas_pagadas']} · Pendientes: {totals['cuotas_pendientes']} · Total pagado: {_money(totals['pagado'])} · Saldo: <b>{_money(loan.saldo)}</b>", styles["Normal"]),
             Spacer(1, 5 * mm), _styled_table(rows, [42*mm, 30*mm, 30*mm, 35*mm, 38*mm])]
    return _build_pdf("Estado de préstamo", loan.empresa, story)


def employee_document_pdf(employee, kind, *, document_request=None):
    """Compatibilidad privada. No seleccionar contratos ni recrear históricos desde maestros."""
    from django.core.exceptions import ValidationError
    from rrhh.documentos_gh import sello
    from rrhh.pdf_gh import pdf_gh
    s = document_request
    if (not s or s.estado != "BORRADOR" or s.documento_id or s.tipo != kind
            or s.empresa_id != employee.empresa_id or s.empleado_id != employee.pk):
        raise ValidationError("Use una solicitud explícita en borrador o consulte su PDF archivado.")
    ctx = s.snapshot.get("documental")
    if (not ctx or ctx["empresa_id"] != employee.empresa_id or ctx["empleado"]["id"] != employee.pk
            or ctx["tipo"] != kind or sello(ctx) != s.snapshot.get("huella")):
        raise ValidationError("No hay una revisión completa de este expediente.")
    return pdf_gh(ctx, borrador=True)
