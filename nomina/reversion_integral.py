"""Anulación de la corrida completa, nunca del asiento suelto."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from contabilidad.models import AsientoContable
from contabilidad.services import revertir_asiento
from . import loan_services, deduction_services, payment_services, remesas
from .capital import autorizar, auditar
from .models import (
    AplicacionObligacionNomina, CuotaPrestamoEmpleado, FuenteRegaliaPascual, HistorialNomina,
    Nomina, ObligacionPagoNomina, PagoNomina, PrestamoEmpleado, RemesaNomina, ReversionDevengo,
)


def _dependencias(payroll):
    details = list(payroll.detalles.select_for_update().order_by("pk"))
    if not details or any(d.empleado.empresa_id != payroll.empresa_id for d in details):
        raise ValidationError("Faltan detalles propios.")
    if FuenteRegaliaPascual.objects.filter(regalia__empresa=payroll.empresa,
            clave_fuente__in=[f"NOMINA:{line.pk}" for line in details]).exists():
        raise ValidationError("La corrida ya respalda un cálculo anual; resuelva primero esa dependencia.")
    if Nomina.objects.filter(empresa=payroll.empresa, periodo__hasta__gt=payroll.periodo.hasta,
            estado__in=("APROBADA","CERRADA","PAGADA","CALCULADA"),
            detalles__empleado_id__in=[x.empleado_id for x in details]).exists():
        raise ValidationError("Existen períodos posteriores dependientes.")
    return details


def _cuotas(payroll):
    from .models import CobroCapital
    quotas = list(payroll.cuotas_prestamos.select_for_update().order_by("prestamo_id"))
    data = []
    from .models import LineaDetalleNomina
    lines=list(LineaDetalleNomina.objects.select_for_update(of=("self",)).filter(
        detalle__nomina=payroll,concepto__codigo="PRESTAMO").select_related("detalle","concepto"))
    if len(lines)!=len(quotas):
        raise ValidationError("No coinciden las cuotas del auxiliar y del recibo.")
    for q in quotas:
        loan = PrestamoEmpleado.objects.select_for_update().get(
            pk=q.prestamo_id, empresa=payroll.empresa, empleado__empresa=payroll.empresa)
        if not any(item.detalle.empleado_id==loan.empleado_id and item.concepto.empresa_id==loan.empresa_id
                and item.snapshot.get("cuota_id")==q.pk and item.snapshot.get("prestamo_id")==loan.pk
                and item.monto==q.monto for item in lines):
            raise ValidationError("La cuota no corresponde al devengo original.")
        if (q.estado != "APLICADA" or not q.pagada or loan.saldo != q.saldo_posterior
                or q.saldo_anterior != loan.saldo+q.monto or loan.estado not in ("ACTIVO", "PAGADO")
                or not payroll.detalles.filter(empleado=loan.empleado).exists()
                or loan.cuotas_detalle.exclude(pk=q.pk).filter(
                    Q(estado="PROVISIONAL") | Q(estado="APLICADA", numero__gte=q.numero)).exists()
                or CobroCapital.objects.filter(prestamo=loan, salida=None, fecha__gte=q.fecha).exists()):
            raise ValidationError("Cuota no aplicada o con otro movimiento dependiente.")
        data.append([q.pk,loan.pk,str(q.monto),str(loan.saldo),str(q.saldo_anterior)])
    for sub in payroll.aplicaciones_obligaciones.select_for_update().order_by("obligacion_id"):
        shared = sub.obligacion.__class__.objects.select_for_update().get(
            pk=sub.obligacion_id, empresa=payroll.empresa)
        if (sub.estado != "APLICADA" or shared.aplicaciones.exclude(nomina=payroll).filter(
                estado__in=("PROVISIONAL","APLICADA")).exists()):
            raise ValidationError("Revise el cierre de cuotas compartidas antes de revertir.")
    return data


@transaction.atomic
def revertir_devengo(*, context, nomina, motivo, soporte, retornos):
    """retornos: un folio de retorno bancario verificado por cada salida propia activa."""
    autorizar(context,"nomina.change_nomina","nomina.revertir_pago_nomina",
              "nomina.add_reversiondevengo","contabilidad.contabilizar_asiento")
    n = Nomina.objects.select_for_update(of=("self",)).select_related("periodo").get(
        empresa=context.empresa,pk=nomina.pk,periodo__empresa=context.empresa)
    motivo, soporte = motivo.strip(), soporte.strip()
    refs = {str(k):str(v).strip() for k,v in retornos.items()}
    if (not 5 <= len(motivo)<=200 or not 5<=len(soporte)<=96 or
            any(not x.isprintable() or not 5<=len(x)<=80 for x in refs.values()) or len(set(x.upper() for x in refs.values()))!=len(refs)):
        raise ValidationError("Falta motivo o soporte único de la rectificación.")
    prior = ReversionDevengo.objects.filter(nomina=n,empresa=context.empresa).first()
    if prior:
        if (prior.motivo,prior.soporte,prior.enlaces["soportes"])!=(motivo,soporte,refs):
            raise ValidationError("Ese devengo ya fue compensado.")
        return prior
    if ReversionDevengo.objects.filter(empresa=context.empresa, soporte__iexact=soporte).exists():
        raise ValidationError("El folio de rectificación ya se utilizó en otra nómina.")
    if n.estado not in {"CERRADA","APROBADA"} or n.periodo.estado!="CERRADO" or n.periodo.naturaleza!="ORDINARIA":
        raise ValidationError("Solo puede compensar un devengo ordinario cerrado en un libro abierto.")
    details = _dependencias(n)
    sources = list(ObligacionPagoNomina.objects.filter(
        detalle_nomina__nomina=n, empresa=context.empresa, origen_tipo="NOMINA"
    ).select_for_update(of=("self",)).order_by("pk"))
    if any(o.constancias_fiscales.exists() for o in sources):
        raise ValidationError("Revise el expediente y las remesas fiscales antes de revertir.")
    if len(sources)!=len(details):
        raise ValidationError("La corrida no está contabilizada íntegramente.")
    data = {"soportes":refs,"aplicaciones":[],"asientos":[],"cuotas":_cuotas(n)}
    docs, entries = {}, {}
    for ob in sources:
        if (ob.empleado_id != ob.detalle_nomina.empleado_id or not ob.reconocida_en or ob.estado in
                ("BLOQUEADA","EXCESO","REVERSADA") or ob.importe_reconocido != ob.detalle_nomina.neto):
            raise ValidationError("El devengo ya no concuerda con el empleado o su neto.")
        entry=AsientoContable.objects.select_for_update(of=("self",)).get(
            pk=ob.asiento_reconocimiento_id,empresa=context.empresa,origen_tipo="NOMINA_RECONOCIMIENTO",
            origen_id=str(ob.pk),estado="CONTABILIZADO",moneda_id=ob.moneda_id)
        from .remesas import terceros
        terceros(ob, lock=True)
        if entry.fecha!=n.periodo.hasta or entry.periodo.estado!="ABIERTO" or entry.fecha>timezone.localdate():
            raise ValidationError("Corte de origen cerrado, futuro o no conciliable.")
        entries[ob.pk]=entry
        payouts=list(ob.pagos.select_for_update().filter(empresa=context.empresa,estado="EFECTIVO").order_by("pk"))
        if ob.importe_pagado!=sum(pay.monto for pay in payouts):
            raise ValidationError("Descuadre previo en los pagos.")
        for pay in payouts:
            if (pay.aplicacion_movimiento.origen!="GENERADO" or not pay.asiento_pago_id
                    or pay.movimiento_tesoreria.conciliado or pay.fecha>timezone.localdate()
                    or pay.fecha!=timezone.localdate()):
                raise ValidationError("Resuelva egresos vinculados, conciliados o de otro corte antes de compensar.")
            docs[f"pago:{pay.pk}"]=pay
        for r in ob.remesas.select_for_update().filter(empresa=context.empresa,retorno=None).order_by("pk"):
            docs[f"remesa:{r.pk}"]=r
    if refs.keys()!=docs.keys():
        raise ValidationError("Se exige constancia de retorno individual de cada desembolso efectivo.")
    for obj in docs.values():
        if isinstance(obj, RemesaNomina):
            ret=remesas.revertir_remesa(context=context,remesa=obj,motivo=motivo)
            data["aplicaciones"].append(["remesa",obj.pk,ret.retorno_id,ret.contrapartida_id])
        else:
            ret=payment_services.reverse_payment(context=context,payment=obj,reason=motivo)
            if not ret.movimiento_reverso_id or not ret.asiento_reverso_id:
                raise ValidationError("La devolución no tiene ambas contrapartidas.")
            data["aplicaciones"].append(["pago",obj.pk,ret.movimiento_reverso_id,ret.asiento_reverso_id])
    record=ReversionDevengo.objects.create(empresa=context.empresa,nomina=n,usuario=context.usuario,
                                          motivo=motivo,soporte=soporte,enlaces=data)
    for ob in sources:
        ob.refresh_from_db()
        if ob.importe_pagado or ob.remesas.filter(retorno=None).exists() or ob.pagos.filter(estado="EFECTIVO").exists():
            raise ValidationError("Aún hay aplicaciones activas.")
        ob.estado="REVERSADA"
        ob.incidencia=f"Devengo compensado por expediente #{record.pk}."
        ob.save(update_fields=["estado","incidencia"])
        entry=entries[ob.pk]
        contra=revertir_asiento(context=context,asiento=entry,motivo=motivo,devengo=record)
        data["asientos"].append([ob.pk,entry.pk,contra.pk])
    loan_services.reverse_payroll_loans(n)
    deduction_services.reverse_payroll_obligations(n)
    record.enlaces=data
    record.save(update_fields=("enlaces",))
    HistorialNomina.objects.create(nomina=n,estado_anterior=n.estado,estado_nuevo="REVERSADA")
    n.estado="REVERSADA"
    n.save(update_fields=["estado"])
    auditar(context,record,"Devengo y auxiliares revertidos con soporte.",dict(data,nomina=n.pk,motivo=motivo,soporte=soporte))
    return record
