"""Aplicaciones de pasivos a terceros. No inicia transferencias bancarias."""
import hashlib
from decimal import Decimal
from uuid import UUID
from xml.sax.saxutils import escape

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, Spacer

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from compras.models import Proveedor
from conduces.tenant_context import empresa_operativa_usuario
from contabilidad.api import contabilizar
from contabilidad.models import AsientoContable, CuentaContable
from contabilidad.services import revertir_asiento
from tesoreria.api import registrar_egreso, revertir_egreso
from tesoreria.models import CuentaBancariaEmpresa, MovimientoTesoreria

from .documents import _build_pdf, _styled_table
from .models import ObligacionPagoNomina, RemesaNomina
from .payment_services import _active_rule, _require, ZERO


def _authorize(context, reverse=False):
    if not context.usuario or not context.usuario.is_active or not context.empresa:
        raise PermissionDenied
    actual = empresa_operativa_usuario(context.usuario)
    if not actual or actual.pk != context.empresa.pk or not actual.activa:
        raise PermissionDenied
    _require(context, "nomina.view_remesanomina")
    _require(context, "nomina.revertir_remesa" if reverse else "nomina.registrar_remesa")
    _require(context, "nomina.revertir_pago_nomina" if reverse else "nomina.registrar_pago_nomina")
    _require(context, "contabilidad.contabilizar_asiento")


def _lock(context, pk):
    o = ObligacionPagoNomina.objects.select_for_update(of=("self",)).select_related(
        "detalle_nomina__nomina__periodo", "moneda",
    ).filter(pk=pk, empresa=context.empresa, empleado__empresa=context.empresa,
             moneda__empresa=context.empresa,
             ).first()
    if not o or (o.regalia_id and (o.regalia.empresa_id!=o.empresa_id or o.regalia.empleado_id!=o.empleado_id)) or (
            o.detalle_nomina_id and (o.detalle_nomina.nomina.empresa_id!=o.empresa_id or
            o.detalle_nomina.empleado_id!=o.empleado_id)):
        raise ValidationError("Obligación de nómina no disponible.")
    return o


def _impuesto(obligation, lock):
    from .fiscal import fuentes
    event = fuentes(obligation, lock)
    if not event or not event.asiento_id:
        return []
    line = event.asiento.lineas.select_related("cuenta__plan").get(credito=obligation.retencion_documentada)
    if (line.cuenta.empresa_id!=obligation.empresa_id or line.cuenta.plan.empresa_id!=obligation.empresa_id or
            line.cuenta.tipo!="PASIVO" or line.cuenta.naturaleza!="CREDITO"):
        raise ValidationError("Contrapartida de ISR no identificable.")
    past = obligation.remesas.filter(empresa_id=obligation.empresa_id, linea=line)
    sent = past.filter(retorno=None).aggregate(m=Sum("monto",default=ZERO))["m"]
    return [dict(linea=line,concepto="ISR",aplicado=sent,pendiente=line.credito-sent,
                 acreedor_id=past.values_list("acreedor_id",flat=True).first())]


def terceros(obligation, *, lock=False):
    """Solo créditos identificables del asiento original, nunca el activo del préstamo."""
    if obligation.regalia_id:
        return _impuesto(obligation, lock)
    if not obligation.asiento_reconocimiento_id or not obligation.detalle_nomina_id:
        return []
    if (obligation.detalle_nomina.nomina.empresa_id != obligation.empresa_id
            or obligation.empleado.empresa_id != obligation.empresa_id
            or obligation.detalle_nomina.empleado_id != obligation.empleado_id):
        raise ValidationError("Detalle de nómina no identificable.")
    entries = AsientoContable.objects.filter(
        empresa_id=obligation.empresa_id, moneda_id=obligation.moneda_id, estado="CONTABILIZADO",
        origen_tipo="NOMINA_RECONOCIMIENTO", origen_id=str(obligation.pk),
        diario__empresa_id=obligation.empresa_id, periodo__empresa_id=obligation.empresa_id,
    )
    if lock:
        entries = entries.select_for_update(of=("self",))
    entry = entries.filter(pk=obligation.asiento_reconocimiento_id).first()
    if not entry:
        raise ValidationError("Devengo sin asiento vigente y conciliado.")
    credits = list(entry.lineas.select_related("cuenta__plan").filter(credito__gt=ZERO).order_by("pk"))
    net = obligation.importe_reconocido
    # El motor agrupaba las deducciones por cuenta y no rotulaba neto ni aportes.
    # En asientos anteriores, comprobar la estructura completa o bloquear por ambigüedad.
    if net and (not credits or credits[0].credito != net):
        raise ValidationError("No se identifica el neto en el devengo.")
    original = obligation.detalle_nomina
    if (original.neto != net or original.aportes + original.ingresos != entry.total_debito
            or sum((x.credito for x in credits), ZERO) != entry.total_debito):
        raise ValidationError("La obligación no cuadra con el asiento aprobado.")
    lines = credits[int(bool(net)):]
    if original.aportes and (not lines or lines[-1].credito != original.aportes):
        raise ValidationError("No se identifican los aportes del devengo.")
    if len({line.cuenta_id for line in credits}) != len(credits):
        raise ValidationError("Pasivos agrupados sin identificación inequívoca. Revise el auxiliar.")
    rows = []
    for item in lines:
        if item.cuenta.empresa_id != obligation.empresa_id or item.cuenta.plan.empresa_id != obligation.empresa_id:
            raise ValidationError("El pasivo no corresponde a la empresa.")
        if item.cuenta.tipo == "ACTIVO" and item.cuenta.naturaleza == "DEBITO" and not (
                original.aportes and item == lines[-1]):
            continue
        if (not item.cuenta.activa or not item.cuenta.acepta_movimientos
                or item.cuenta.tipo != "PASIVO" or item.cuenta.naturaleza != "CREDITO"):
            raise ValidationError("Clasifique la contrapartida antes de remitirla.")
        kind = "APORTES" if original.aportes and item == lines[-1] else "RETENCION"
        history = obligation.remesas.filter(empresa_id=obligation.empresa_id, linea=item)
        paid = history.filter(retorno=None).aggregate(s=Sum("monto", default=ZERO))["s"]
        rows.append(dict(linea=item, concepto=kind, aplicado=paid, pendiente=item.credito - paid,
                         acreedor_id=history.values_list("acreedor_id", flat=True).first()))
    return rows + _impuesto(obligation, lock)


def destino(context, row):
    # Ningún acreedor implícito. Una subcuenta de tercero por beneficiario.
    config = _active_rule(context, "REMESA_NOMINA").configuracion
    if not isinstance(config, dict) or not isinstance(config.get("acreedores"), dict):
        raise ValidationError("Revise el catálogo de acreedores por subcuenta.")
    code = row["linea"].cuenta.codigo
    value = (config.get("acreedores") or {}).get(code)
    if (not value or not str(value).isascii() or not str(value).isdigit()
            or len(str(value)) > 18
            or (row["acreedor_id"] and str(row["acreedor_id"]) != str(value))):
        raise ValidationError("Falta un acreedor único y consistente para el pasivo.")
    if not isinstance(config.get("bancos"), dict) or not config.get("bancos"):
        raise ValidationError("Revise la asignación banco / cuenta de mayor.")
    return int(value), config.get("bancos") or {}


def _receipt(r):
    style = getSampleStyleSheet()
    data = [
        ["Origen / obligación", f"{r.obligacion.origen_tipo} / {r.obligacion_id}"],
        ["Devengo / línea", f"{r.linea.asiento_id} / {r.linea_id}"],
        ["Concepto / pasivo", f"{r.concepto} · {r.linea.cuenta.codigo}"],
        ["Fecha de aplicación", r.fecha.isoformat()],
        ["Acreedor", Paragraph(escape(r.acreedor.razon_social), style["Normal"])],
        ["Referencia", Paragraph(escape(r.referencia), style["Normal"])],
        ["Egreso / asiento", f"{r.egreso_id} / {r.asiento_id}"],
        ["Importe", f"{r.obligacion.moneda.moneda.codigo}  {format(r.monto, ',.2f')}"],
        ["Operador", f"#{r.usuario_id}"],
    ]
    story = [Paragraph(f"Remesa de nómina #{r.pk}", style["Heading1"]), Spacer(1, 12),
             _styled_table([["Concepto", "Detalle"]] + data, [154, 318]), Spacer(1, 18),
             Paragraph("Constancia interna original. No acredita conciliación bancaria. "
                       "Las reversiones se documentan por separado.", style["Normal"])]
    return _build_pdf("Remesa de nómina", r.empresa, story)


def _audit(context, remesa, description):
    registrar_evento(
        empresa=context.empresa, usuario=context.usuario, request=context.request, objeto=remesa,
        modulo="nomina", accion=EventoAuditoria.Accion.OTRO, descripcion=description,
        datos_nuevos={"obligacion": remesa.obligacion_id, "linea": remesa.linea_id,
                      "monto": str(remesa.monto), "referencia": remesa.referencia,
                      "acreedor": remesa.acreedor_id, "egreso": remesa.egreso_id, "asiento": remesa.asiento_id,
                      "retorno": remesa.retorno_id, "reversion": remesa.contrapartida_id,
                      "motivo": remesa.motivo, "sha256": remesa.sha256},
    )


def _validar_cobertura_temporal(obligacion, linea, fecha, monto):
    """El egreso consume desde su fecha; el retorno libera desde la suya, no antes."""
    # La obligación ya está bloqueada, igual que en revertir_remesa. No basta
    # mirar el disponible actual ni el corte inicial: también hay tramos posteriores.
    cambios = {fecha: monto}
    historial = obligacion.remesas.filter(
        empresa_id=obligacion.empresa_id, linea=linea
    ).values_list("fecha", "monto", "retorno__fecha")
    for salida, importe, retorno in historial:
        cambios[salida] = cambios.get(salida, ZERO) + importe
        if retorno is not None:
            if retorno < salida:
                raise ValidationError("El retorno de la remesa precede a su egreso.")
            cambios[retorno] = cambios.get(retorno, ZERO) - importe
    aplicado = ZERO
    for dia in sorted(cambios):
        aplicado += cambios[dia]
        if dia >= fecha and aplicado > linea.credito:
            raise ValidationError("La remesa supera la cobertura del pasivo en el período solicitado.")


@transaction.atomic
def remitir(*, context, obligacion, linea, acreedor, cuenta, monto, fecha, referencia, clave):
    _authorize(context)
    src = _lock(context, obligacion.pk)
    referencia = referencia.strip()
    try:
        monto = Decimal(str(monto))
        token = UUID(str(clave))
    except (ValueError, ArithmeticError) as exc:
        raise ValidationError("Importe o identificador de operación no válido.") from exc
    if not monto.is_finite():
        raise ValidationError("Introduzca una cantidad monetaria finita.")
    DecimalValidator(18, 2)(monto)
    if not referencia or not referencia.isprintable() or len(referencia) > 80 or monto <= ZERO:
        raise ValidationError("Referencia e importe positivo requeridos.")
    previous = RemesaNomina.objects.filter(empresa=context.empresa, clave=token).first()
    if previous:
        if (previous.obligacion_id, previous.linea_id, previous.acreedor_id, previous.cuenta_id,
                previous.monto, previous.fecha, previous.referencia) != (
                src.pk, linea.pk, acreedor.pk, cuenta.pk, monto, fecha, referencia):
            raise ValidationError("La clave identifica otra remesa.")
        return previous
    if fecha > timezone.localdate():
        raise ValidationError("Una orden futura no es un depósito efectivo.")
    if src.estado in {"BLOQUEADA","REVERSADA"}:
        raise ValidationError("Devengo bloqueado o reversado.")
    if src.detalle_nomina_id:
        payroll = src.detalle_nomina.nomina
        if (payroll.estado not in ("APROBADA", "CERRADA") or payroll.requiere_revision
                or payroll.periodo.empresa_id != context.empresa.pk or src.estado in {"BLOQUEADA", "REVERSADA"}):
            raise ValidationError("Revise la aprobación del período y la obligación.")
    elif src.regalia.estado not in {"PENDIENTE_PAGO","PAGADA"} or src.regalia.requiere_revision:
        raise ValidationError("Regalía no aprobada.")
    line = next((x for x in terceros(src, lock=True) if x["linea"].pk == linea.pk), None)
    if (not line or monto > line["pendiente"] or fecha < line["linea"].asiento.fecha
            or not line["linea"].cuenta.activa or not line["linea"].cuenta.acepta_movimientos):
        raise ValidationError("Importe, fecha o partida sin cobertura en el pasivo.")
    _validar_cobertura_temporal(src, line["linea"], fecha, monto)
    expected, banks = destino(context, line)
    creditor = Proveedor.objects.select_for_update().filter(
        empresa=context.empresa, pk=acreedor.pk, estado="ACTIVO", bloqueado=False,
    ).first()
    if not creditor or expected != creditor.pk:
        raise ValidationError("El tercero no corresponde al pasivo autorizado.")
    bank = CuentaBancariaEmpresa.objects.select_for_update().filter(
        empresa=context.empresa, pk=cuenta.pk, moneda_id=src.moneda_id, activa=True,
    ).first()
    if not bank or not src.moneda.activa or not src.moneda.es_base:
        raise ValidationError("Banco, empresa o moneda no habilitados.")
    ledger = CuentaContable.objects.filter(
        empresa=context.empresa, plan__empresa=context.empresa, plan_id=line["linea"].cuenta.plan_id, tipo="ACTIVO", activa=True,
        acepta_movimientos=True, codigo=banks.get(str(bank.pk)),
    ).first()
    if not ledger or ledger.naturaleza != "DEBITO":
        raise ValidationError("Configure la cuenta contable del banco de la remesa.")
    if RemesaNomina.objects.filter(empresa=context.empresa, cuenta=bank, referencia=referencia).exists():
        raise ValidationError("Ya se utilizó esta referencia bancaria.")

    r = RemesaNomina.objects.create(
        empresa=context.empresa, usuario=context.usuario, obligacion=src, cuenta=bank, fecha=fecha,
        concepto=line["concepto"], linea=line["linea"], acreedor=creditor, monto=monto,
        referencia=referencia, clave=token,
    )
    kind = "REMESA_NOMINA"
    if MovimientoTesoreria.objects.filter(empresa=context.empresa, referencia=f"{kind}:{r.pk}").exists():
        raise ValidationError("La referencia se encuentra en uso por un egreso externo.")
    dto = registrar_egreso(context=context, origen_tipo=kind, origen_id=r.pk, fecha=fecha,
                           monto=monto, referencia=referencia, cuenta_id=bank.pk)
    r.egreso = MovimientoTesoreria.objects.get(
        pk=dto.id, empresa=context.empresa, monto=monto,
        cuenta=bank, fecha=fecha, tipo="EGRESO", referencia=f"REMESA_NOMINA:{r.pk}",
    )
    r.asiento = contabilizar(
        context=context, origen_tipo=kind, origen_id=r.pk, fecha=fecha, moneda=src.moneda,
        concepto=f"Remesa {r.pk} · pasivo {src.pk} · acreedor {creditor.pk}",
        lineas=[{"cuenta": r.linea.cuenta, "debito": monto}, {"cuenta": ledger, "credito": monto}],
    )
    r.comprobante = _receipt(r)
    r.sha256 = hashlib.sha256(r.comprobante).hexdigest()
    r.save(update_fields=("asiento", "egreso", "comprobante", "sha256"))
    _audit(context, r, "Remesa registrada contra el pasivo de nómina.")
    return r


@transaction.atomic
def revertir_remesa(*, context, remesa, motivo):
    _authorize(context, reverse=True)
    ref = RemesaNomina.objects.get(empresa=context.empresa, pk=remesa.pk)
    src = _lock(context, ref.obligacion_id)
    r = RemesaNomina.objects.select_for_update().get(pk=ref.pk, empresa=context.empresa, obligacion=src)
    if r.retorno_id:
        return r
    today = timezone.localdate()
    if not motivo or not 5 <= len(motivo.strip()) <= 200 or today < r.fecha:
        raise ValidationError("Fecha o motivo de reverso no válido.")
    movement = MovimientoTesoreria.objects.select_for_update().get(
        pk=r.egreso_id, empresa=context.empresa, cuenta_id=r.cuenta_id, monto=r.monto, tipo="EGRESO",
    )
    if (movement.conciliado
            or r.cuenta.empresa_id != context.empresa.pk or r.acreedor.empresa_id != context.empresa.pk
            or r.linea.asiento.empresa_id != context.empresa.pk
            or r.linea.cuenta.empresa_id != context.empresa.pk):
        raise ValidationError("Debe desconciliar y cotejar el egreso antes de revertir.")
    entry = AsientoContable.objects.select_for_update().get(
        pk=r.asiento_id, empresa=context.empresa, moneda=src.moneda, origen_tipo="REMESA_NOMINA",
        origen_id=str(r.pk), estado="CONTABILIZADO",
    )
    if (entry.fecha != r.fecha or entry.total_debito != r.monto or movement.fecha != r.fecha
            or not entry.lineas.filter(cuenta_id=r.linea.cuenta_id, debito=r.monto, credito=ZERO).exists()
            or entry.total_credito != r.monto or r.linea.asiento.estado != "CONTABILIZADO"
            or (r.linea.asiento_id != src.asiento_reconocimiento_id and not src.constancias_fiscales.filter(
                empresa=context.empresa, asiento_id=r.linea.asiento_id, empleado=src.empleado).exists())
            or r.cuenta.moneda_id != src.moneda_id
            or movement.referencia != f"REMESA_NOMINA:{r.pk}"):
        raise ValidationError("El egreso no cuadra con el asiento o el pasivo de origen.")
    r.contrapartida = revertir_asiento(context=context, asiento=entry, motivo=motivo, remesa=r)
    dto = revertir_egreso(context=context, origen_tipo="REMESA_NOMINA", origen_id=r.pk,
                          motivo=motivo, fecha_reversion=r.contrapartida.fecha)
    r.retorno = MovimientoTesoreria.objects.get(
        pk=dto.id, tipo="INGRESO", empresa=context.empresa, monto=r.monto,
        fecha=r.contrapartida.fecha, cuenta_id=r.cuenta_id,
        referencia=f"REVERSO_EGRESO:REMESA_NOMINA:{r.pk}",
    )
    r.motivo, r.revertida_por, r.revertida_en = motivo.strip(), context.usuario, timezone.now()
    r.save(update_fields=("retorno", "contrapartida", "motivo", "revertida_por", "revertida_en"))
    _audit(context, r, "Remesa revertida con contrapartida.")
    return r
