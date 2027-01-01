"""Recuperación de capital propio. No es ingreso de explotación ni pago salarial."""
import hashlib
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from auditoria.models import EventoAuditoria
from auditoria.services import registrar_evento
from contabilidad.api import contabilizar
from contabilidad.models import CuentaContable
from contabilidad.services import revertir_asiento
from conduces.tenant_context import empresa_operativa_usuario
from tesoreria.api import registrar_ingreso, revertir_movimiento
from tesoreria.models import CuentaBancariaEmpresa, MovimientoTesoreria

from .models import CobroCapital, PrestamoEmpleado
from .payment_services import _active_rule, _base_currency

D = Decimal


def autorizar(context, *permisos):
    u, e = context.usuario, context.empresa
    if not u or not u.is_active or not e or not e.activa:
        raise PermissionDenied
    actual = empresa_operativa_usuario(u)
    if not actual or actual.pk != e.pk or not u.has_perms(permisos):
        raise PermissionDenied


def auditar(ctx, obj, descripcion, datos):
    registrar_evento(empresa=ctx.empresa, usuario=ctx.usuario, request=ctx.request, objeto=obj,
                     modulo="nomina", accion=EventoAuditoria.Accion.OTRO,
                     descripcion=descripcion, datos_nuevos=datos)


def importe(v):
    try:
        m = D(str(v))
    except ArithmeticError as exc:
        raise ValidationError("Importe inválido.") from exc
    DecimalValidator(18, 2)(m)
    if not m.is_finite() or m <= 0:
        raise ValidationError("Importe no positivo o no finito.")
    return m.quantize(D(".01"))


def _loan(context, pk):
    item = PrestamoEmpleado.objects.select_for_update(of=("self",)).filter(
        pk=pk, empresa=context.empresa, empleado__empresa=context.empresa, tipo="PRESTAMO"
    ).first()
    if not item:
        raise ValidationError("Préstamo propio no disponible para esta empresa.")
    return item


def _open(loan):
    if loan.cuotas_detalle.filter(estado="PROVISIONAL").exists():
        raise ValidationError("Una nómina reservó una cuota. Revise la provisión antes de cobrar o revertir.")
    if loan.saldo != loan.principal - loan.cuotas_detalle.filter(estado="APLICADA").aggregate(
        suma=Sum("monto", default=0))["suma"] - loan.abonos_banco.filter(salida=None).aggregate(
            suma=Sum("monto", default=0))["suma"]:
        raise ValidationError("El saldo no concilia con el historial del auxiliar.")



def aplicar_plan(loan, por_nomina):
    """Repartir una sola vez el capital efectivamente cobrado, desde el inicio del plan."""
    # Una cuota aplicada puede cubrir solo el remanente de un tramo. El número
    # de descuentos no indica cuánto del abono bancario queda por consumir.
    credited = loan.abonos_banco.filter(salida=None).aggregate(
        suma=Sum("monto", default=0)
    )["suma"]
    credited += loan.cuotas_detalle.filter(estado="APLICADA").aggregate(
        suma=Sum("monto", default=0)
    )["suma"]
    for n in range(1, loan.cuotas + 1):
        # El último tramo absorbe el residuo original. No alargar un plan ya agotado.
        base = min(loan.monto_cuota, loan.principal - loan.monto_cuota*(n-1))
        if n == loan.cuotas:
            base = loan.principal - loan.monto_cuota*(n-1)
        if base <= 0:
            raise ValidationError("El calendario de cuotas no concilia.")
        if credited < base:
            if n <= por_nomina:
                raise ValidationError("El historial de cuotas no concilia con el calendario.")
            return n, min(loan.saldo, base - credited)
        credited -= base
    return loan.cuotas+1, D(0)


def _receipt(row):
    from .documents import _build_pdf, _styled_table
    from reportlab.platypus import Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    from xml.sax.saxutils import escape
    hdr = getSampleStyleSheet()
    info = [["Referencia", Paragraph(escape(row.referencia), hdr["Normal"])],
            ["Empresa / empleado", f"{row.empresa_id} / {row.prestamo.empleado_id}"],
            ["Contrato / fecha", f"#{row.prestamo_id} · {row.fecha.isoformat()}"],
            ["Ingreso / asiento", f"{row.movimiento_id} / {row.asiento_id}"],
            ["Principal cobrado", f"{row.cuenta.moneda.moneda.codigo} {row.monto:,.2f}"],
            ["Saldo al emitir", f"{row.prestamo.saldo:,.2f}"]]
    for a in row.distribucion:
        info.append(["Cuota "+str(a["cuota"]), a["valor"]])
    return _build_pdf("Abono de capital", row.empresa, [Paragraph(f"Recibo privado de capital #{row.pk}", hdr["Heading1"]),
                       Spacer(1, 14), _styled_table([["Aplicación","Detalle"]]+info, [153,310]),
                       Paragraph("No es una venta. Un retorno posterior figura por separado.", hdr["Normal"])])


def _event(ctx, row, msg):
    auditar(ctx, row, msg, {"prestamo": row.prestamo_id, "capital": str(row.monto),
            "distribucion": row.distribucion, "asiento": row.asiento_id, "ingreso": row.movimiento_id,
            "referencia": row.referencia, "salida": row.salida_id, "contrapartida": row.contrapartida_id,
            "motivo": row.motivo, "sha256": row.sha256})


@transaction.atomic
def cobrar(*, context, prestamo, monto, fecha, cuenta, referencia, clave):
    autorizar(context, "nomina.add_cobrocapital", "nomina.view_prestamoempleado",
              "tesoreria.add_movimientotesoreria", "contabilidad.contabilizar_asiento")
    loan = _loan(context, prestamo.pk)
    value = importe(monto)
    ref = referencia.strip().upper()
    try:
        key = UUID(str(clave))
    except ValueError as exc:
        raise ValidationError("Clave de operación inválida.") from exc
    bank = CuentaBancariaEmpresa.objects.select_for_update().filter(
        empresa=context.empresa, pk=cuenta.pk, activa=True, moneda=_base_currency(context.empresa)).first()
    if not bank or not ref or not ref.isprintable() or len(ref)>80:
        raise ValidationError("Cuenta o referencia bancaria inválida.")
    old = CobroCapital.objects.filter(empresa=context.empresa, clave=key).first()
    if old:
        if (old.prestamo_id, old.monto, old.fecha, old.cuenta_id, old.referencia) != (
                loan.pk, value, fecha, bank.pk, ref):
            raise ValidationError("La misma clave requiere el contenido original.")
        return old
    if (loan.estado!="ACTIVO" or value>loan.saldo or not loan.fecha or not loan.fecha<=fecha<=timezone.localdate()
            or loan.cuotas_detalle.filter(estado="APLICADA", fecha__gt=fecha).exists()
            or loan.abonos_banco.filter(fecha__gt=fecha).exists()):
        raise ValidationError("Saldo, estado o fecha del cobro no admisibles.")
    if CobroCapital.objects.filter(empresa=context.empresa, cuenta=bank, referencia=ref).exists():
        raise ValidationError("Referencia bancaria ya aplicada.")
    _open(loan)
    rule = _active_rule(context, "NOMINA_RECONOCIMIENTO").configuracion
    src = (rule.get("pasivos_conceptos") or {}).get("PRESTAMO")
    dst = (_active_rule(context, "REMESA_NOMINA").configuracion.get("bancos") or {}).get(str(bank.pk))
    accounts = CuentaContable.objects.filter(empresa=context.empresa, plan__empresa=context.empresa,
                                              tipo="ACTIVO", naturaleza="DEBITO", activa=True, acepta_movimientos=True)
    ar = accounts.filter(codigo=src).first()
    cash = accounts.filter(codigo=dst).first()
    if not ar or not cash or ar.plan_id != cash.plan_id or ar.pk == cash.pk:
        raise ValidationError("Se requieren cuentas separadas para Banco y préstamos propios en el plan.")
    paid = loan.cuotas_detalle.filter(estado="APLICADA").count()
    num, cap = aplicar_plan(loan, paid)
    rest, pieces = value, []
    while rest:
        if num>loan.cuotas or cap<=0:
            raise ValidationError("El préstamo no tiene cuotas disponibles.")
        debit = min(rest, cap)
        pieces.append({"cuota": num, "valor": str(debit)})
        rest -= debit
        num += 1
        cap = loan.monto_cuota if num < loan.cuotas else loan.principal - (num-1)*loan.monto_cuota
    row = CobroCapital.objects.create(empresa=context.empresa, prestamo=loan, referencia=ref, clave=key,
        usuario=context.usuario, monto=value, fecha=fecha, cuenta=bank, distribucion=pieces)
    dto = registrar_ingreso(context=context, origen_tipo="CAPITAL_RRHH", origen_id=row.pk, fecha=fecha,
                            monto=value, referencia=ref, cuenta_id=bank.pk)
    row.movimiento = MovimientoTesoreria.objects.get(empresa=context.empresa, pk=dto.id, cuenta=bank,
        fecha=fecha, tipo="INGRESO", monto=value, referencia=f"CAPITAL_RRHH:{row.pk}")
    row.asiento = contabilizar(context=context, origen_tipo="CAPITAL_RRHH", origen_id=row.pk, moneda=bank.moneda,
        fecha=fecha, concepto=f"Capital de empleado · abono {row.pk} de préstamo {loan.pk}",
        lineas=[{"cuenta":cash, "debito":value},{"cuenta":ar, "credito":value}])
    loan.saldo -= value
    loan.estado = "ACTIVO" if loan.saldo else "PAGADO"
    loan.save(update_fields=("saldo", "estado"))
    row.recibo = _receipt(row)
    row.sha256 = hashlib.sha256(row.recibo).hexdigest()
    row.save(update_fields=("asiento", "movimiento", "recibo", "sha256"))
    _event(context,row,"Abono externo de capital aplicado.")
    return row


@transaction.atomic
def deshacer_cobro(*, context, cobro, motivo):
    autorizar(context, "nomina.change_cobrocapital", "nomina.view_prestamoempleado",
              "tesoreria.add_movimientotesoreria", "contabilidad.contabilizar_asiento")
    src = CobroCapital.objects.get(empresa=context.empresa, pk=cobro.pk)
    loan = _loan(context, src.prestamo_id)
    row = loan.abonos_banco.select_for_update().get(empresa=context.empresa, pk=src.pk)
    if row.salida_id:
        return row
    if not 5 <= len(motivo.strip()) <= 200:
        raise ValidationError("Indique referencia y motivo del retorno.")
    _open(loan)
    if (row.fecha>timezone.localdate() or loan.estado not in ("ACTIVO","PAGADO")
            or loan.abonos_banco.filter(salida=None,pk__gt=row.pk).exists()
            or loan.cuotas_detalle.filter(estado='APLICADA', nomina__periodo__hasta__gte=row.fecha).exists()):
        raise ValidationError("Existen aplicaciones posteriores. Revise el préstamo antes de revertir.")
    m = MovimientoTesoreria.objects.select_for_update().get(empresa=context.empresa,pk=row.movimiento_id,
        cuenta_id=row.cuenta_id, monto=row.monto, fecha=row.fecha, tipo="INGRESO",referencia=f"CAPITAL_RRHH:{row.pk}")
    if m.conciliado or row.cuenta.empresa_id!=context.empresa.pk:
        raise ValidationError("No revierta un cobro conciliado ni de otra empresa.")
    row.contrapartida = revertir_asiento(context=context,asiento=row.asiento,motivo=motivo,cobro=row)
    dto = revertir_movimiento(context=context,origen_tipo="CAPITAL_RRHH",origen_id=row.pk,motivo=motivo,
                             fecha_reversion=row.contrapartida.fecha, cobro=row)
    row.salida = MovimientoTesoreria.objects.get(pk=dto.id,empresa=context.empresa,tipo="EGRESO",
                                                cuenta_id=row.cuenta_id,monto=row.monto)
    row.motivo, row.revertido_por, row.revertido_en = motivo.strip(), context.usuario, timezone.now()
    row.save(update_fields=("contrapartida","salida","motivo","revertido_en","revertido_por"))
    loan.saldo += row.monto
    loan.estado = "ACTIVO"
    loan.save(update_fields=("saldo","estado"))
    _event(context,row,"Retorno bancario documentado de capital.")
    return row
