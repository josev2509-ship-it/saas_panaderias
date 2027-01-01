"""ISR: separar el devengo laboral de un pago o crédito en cuenta documentado.

Nunca reemplaza la nómina aprobada ni envía declaraciones. Primer evento
íntegro del documento; se rechazan cruces parciales, multiempleo no
conciliado y saldos fiscales a favor sin procedimiento.
"""
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from contabilidad.api import contabilizar
from contabilidad.models import AsientoContable
from .capital import auditar, autorizar
from .models import EvidenciaFiscalNomina as Hecho, ObligacionPagoNomina, ParametroLegalNomina
from .payment_services import _rule_accounts, money, ZERO
from .payroll_engine import calculate_isr_annual, parameter_snapshot


def _exigir(ok, msg):
    if not ok:
        raise ValidationError(msg)


def _importe(value):
    d=Decimal(str(value))
    _exigir(d.is_finite() and d>=0 and d==money(d), "Importe documentado fuera de escala.")
    return money(d)


def _soporte(text):
    _exigir(isinstance(text, str) and 5<=len(text.strip())<=96, "Se requiere una referencia comprobable.")
    return text.strip()


def _firmar(datos):
    return sha256(json.dumps(datos, sort_keys=True, separators=(",",":"), allow_nan=False).encode()).hexdigest()


def _legal(empresa, dia):
    from django.db.models import Q
    ver=ParametroLegalNomina.objects.filter(empresa=empresa,activo=True,vigente_desde__lte=dia).filter(
        Q(vigente_hasta=None)|Q(vigente_hasta__gte=dia))
    _exigir(ver.count()==1,"Falta una única escala vigente en la fecha fiscal.")
    p=ver.get()
    _exigir(p.estado_verificacion=="VERIFICADO" and p.escala_isr and p.fuentes,
            "Falta verificación de escala y fuente para el hecho.")
    return p


def retencion_diferencial(*, legal, base_acumulada, nuevo, retenido_mes):
    """Escala mensual acumulada; no grava la duodécima ni aplica dos veces la exención."""
    total = money(calculate_isr_annual((_importe(base_acumulada)+_importe(nuevo))*12,legal.escala_isr)/12)
    delta=total-_importe(retenido_mes)
    _exigir(delta>=0, "Saldo fiscal a favor: requiere revisión específica.")
    return delta


def fuentes(o, bloquear=False):
    q=o.constancias_fiscales.filter(empresa_id=o.empresa_id,empleado_id=o.empleado_id,
                                    clase__in=("ATRASO","NAVIDAD"))
    if bloquear:
        q=q.select_for_update(of=("self",))
    facts=list(q)
    if not facts:
        return None
    f=facts[0]
    _exigir(len(facts)==1 and f.huella==_firmar(f.datos) and f.datos["obligacion"]==o.pk
            and f.datos["empleado"]==o.empleado_id and f.datos["empresa"]==o.empresa_id
            and money(f.datos["reconocido"])==o.importe_reconocido,"La constancia fiscal no corresponde al origen.")
    if f.asiento_id:
        a=AsientoContable.objects.filter(pk=f.asiento_id,empresa_id=o.empresa_id,moneda_id=o.moneda_id,
            estado="CONTABILIZADO",origen_tipo="ISR_DIFERIDO_RRHH",origen_id=str(f.pk),
            fecha=date.fromisoformat(f.datos["registro"]),total_credito=money(f.datos["adicional"]))
        if bloquear:
            a=a.select_for_update()
        _exigir(a.exists() and f.asiento.total_debito==f.asiento.total_credito and
                f.asiento.lineas.filter(credito=money(f.datos["adicional"]),cuenta__empresa=o.empresa,cuenta__tipo="PASIVO").count()==1,
                "La retención no tiene diario íntegro o vigente.")
    else:
        _exigir(money(f.datos["adicional"])==ZERO,"No se identificó la retención.")
    return f


@transaction.atomic
def sustentar(*,context,obligacion,eventual,hecho,registro,base_mes,retenido_mes,
              referencia,soporte,clasificacion,declaracion="",original=None):
    """El operador certifica las bases y soportes del mismo mes, excluida esta partida.

    eventual = DISPONIBLE, PREVIO o RECTIFICACION. Registro es fecha
    de contabilización del diferencial, no una nueva fecha de devengo.
    """
    autorizar(context,"nomina.add_evidenciafiscalnomina","nomina.reconocer_obligacion_pago",
              "contabilidad.contabilizar_asiento")
    o=ObligacionPagoNomina.objects.select_for_update(of=("self",)).select_related(
        "detalle_nomina__nomina__periodo","regalia").get(empresa=context.empresa,
        pk=obligacion.pk,empleado__empresa=context.empresa,moneda__empresa=context.empresa)
    ref=_soporte(referencia)
    periodo=hecho.strftime("%Y-%m")
    clase="NAVIDAD" if o.regalia_id else "ATRASO"
    doc=dict(empresa=o.empresa_id,empleado=o.empleado_id,obligacion=o.pk,evento=eventual,
             soporte=_soporte(soporte),fecha=hecho.isoformat(),registro=registro.isoformat(),
             base_mes=str(_importe(base_mes)),retenido_mes=str(_importe(retenido_mes)),
             clasificacion=clasificacion,declaracion=declaracion.strip(),anterior=getattr(original,"pk",None),
             reconocido=str(money(o.importe_reconocido)))
    prev=fuentes(o,True)
    if o.constancias_fiscales.filter(clase="OMISION").exists() and eventual!="RECTIFICACION":
        raise ValidationError("La incidencia no puede omitirse al desembolsar.")
    if prev:
        if prev.referencia==ref and all(prev.datos.get(k)==v for k,v in doc.items()):
            return prev
        raise ValidationError("El hecho fiscal está fijado; no se admite repetir o cambiar su base.")
    _exigir(o.detalle_nomina_id or o.regalia_id, "Se requiere un documento original.")
    if o.regalia_id:
        from .models import RegaliaPascual
        o.regalia=RegaliaPascual.objects.select_for_update().get(pk=o.regalia_id, empresa=context.empresa,
                                                                 empleado_id=o.empleado_id)
    else:
        from .models import DetalleNominaEmpleado
        o.detalle_nomina=DetalleNominaEmpleado.objects.select_for_update(of=("self",)).select_related(
            "nomina__periodo").get(pk=o.detalle_nomina_id,nomina__empresa=context.empresa,empleado_id=o.empleado_id)
    _exigir(not o.constancias_fiscales.exclude(empresa=o.empresa,empleado=o.empleado).exists(),
            "El vínculo fiscal no corresponde al expediente.")
    _exigir(not o.remesas.exists() and "fiscal" not in o.snapshot,
            "La obligación ya tiene desembolsos o declaraciones documentadas.")
    _exigir(o.estado=="PENDIENTE" and not o.pagos.exists() and o.reconocida_en and not o.importe_pagado
            and hecho<=registro<=timezone.localdate() and len(declaracion)<=96,"Expediente, fecha o pagos incompatibles.")
    legal=_legal(context.empresa,hecho)
    if o.regalia_id:
        r=o.regalia
        _exigir(r.aprobado_en and timezone.localtime(r.aprobado_en).date()<=hecho and
                money(r.base_devengada+r.base_inicial)==r.total_base and r.snapshot.get("fuentes")==r.fuentes_detalle.count()
                and r.fuentes_detalle.exists() and money(sum(x.importe_elegible for x in r.fuentes_detalle.all()))==r.total_base
                and not r.fuentes_detalle.filter(cobertura_hasta__gt=hecho).exists(),
                "Faltan cálculo de origen definitivo y fuentes anteriores a la liquidación.")
        _exigir(r.empresa_id==o.empresa_id and r.empleado_id==o.empleado_id and r.anio==hecho.year
            and r.aprobado_por_id and r.estado=="PENDIENTE_PAGO" and not r.base_proyectada
            and money(r.total_base/12)==r.duodecima and r.duodecima+r.mejora_acordada==o.importe_reconocido
            and r.mejora_acordada>0 and clasificacion=="MEJORA_NAVIDAD_NO_ORDINARIA"
            and r.duodecima>0 and not original and eventual=="DISPONIBLE"
            and hecho==registro and not declaracion,
            "Solo mejora navideña aprobada, no ordinaria, separada de participación en beneficios y sin proyección.")
        base, retenido = r.mejora_acordada, ZERO
        doc.update(legal_exenta=str(r.duodecima),ordinario=str(r.total_base),mejora=str(base),
                   tss_adicional="0.00",infotep_adicional="0.00",aprobacion=r.aprobado_en.isoformat(),
                   fuente="CT 219 / Decreto 139-98 art. 48 / consulta DGII salario navideño 2023")
        liability=_rule_accounts(context,"REGALIA_RECONOCIMIENTO",("pasivo_regalia",))["pasivo_regalia"]
    else:
        d=o.detalle_nomina
        end=d.nomina.periodo.hasta
        _exigir(d.ingresos-d.deducciones==d.neto and min(d.afp_empleado,d.sfs_empleado,d.isr,d.otros_descuentos)>=0
                and d.afp_empleado+d.sfs_empleado+d.isr+d.otros_descuentos==d.deducciones
                and o.asiento_reconocimiento_id and AsientoContable.objects.filter(
                    empresa=context.empresa,pk=o.asiento_reconocimiento_id,fecha=end,moneda=o.moneda,
                    origen_tipo="NOMINA_RECONOCIMIENTO",origen_id=str(o.pk),estado="CONTABILIZADO").exists(),
                "No concilia el detalle con las bases y el diario laboral.")
        _exigir(d.nomina.empresa_id==o.empresa_id and d.empleado_id==o.empleado_id and d.neto==o.importe_reconocido
            and d.nomina.estado in ("CERRADA","APROBADA") and d.nomina.periodo.naturaleza=="ORDINARIA"
            and d.ingresos==d.salario_periodo and end<=hecho and clasificacion=="ORDINARIO_UNICO"
            and eventual in ("DISPONIBLE","PREVIO","RECTIFICACION"),
            "Se requiere salario ordinario con soporte inequívoco del pago o crédito en cuenta.")
        base, retenido = money(d.ingresos-d.afp_empleado-d.sfs_empleado),d.isr
        doc.update(devengo=end.isoformat(),fuente="Código Tributario art. 307 / decreto 139-98 art. 65")
        liability=_rule_accounts(context,"NOMINA_RECONOCIMIENTO",("pasivo_neto",))["pasivo_neto"]
        if eventual=="DISPONIBLE":
            _exigir(not original and not declaracion and not retenido and hecho==registro and hecho.year>end.year,
                    "Existe retención anterior, falta primer hecho o no cruza el ejercicio.")
        else:
            _soporte(declaracion)
            _exigir(hecho.year==end.year,"Identifique el hecho del ejercicio de origen.")
            if eventual=="RECTIFICACION":
                _exigir(original and Hecho.objects.filter(pk=original.pk,empresa=context.empresa,empleado=o.empleado,
                    obligacion=o,periodo=periodo,clase="OMISION",datos__fecha=doc["fecha"]).exists()
                    and registro.year>hecho.year,"Falta incidencia original y soporte de rectificativa.")
            else:
                _exigir(not original,"No se pudo individualizar la retención histórica.")
    total=retencion_diferencial(legal=legal,base_acumulada=base_mes,nuevo=base,retenido_mes=retenido_mes)
    delta=total-retenido
    _exigir(ZERO<=delta<o.importe_reconocido,"Requiere regularización fiscal individual.")
    if eventual=="PREVIO":
        _exigir(not delta,"Lo retenido difiere de la declaración. Documente la omisión.")
    if eventual=="RECTIFICACION":
        _exigir(delta>0,"No se identifica diferencia a rectificar.")
    doc.update(base=str(base),vigencia=parameter_snapshot(legal),isr_anterior=str(money(retenido)),
               isr_total=str(total),adicional=str(delta),neto=str(money(o.importe_reconocido-delta)))
    fact=Hecho.objects.create(empresa=context.empresa,empleado=o.empleado,clase=clase,periodo=periodo,
        usuario=context.usuario,obligacion=o,referencia=ref,datos=doc,huella=_firmar(doc),anterior=original)
    if delta:
        acc=_rule_accounts(context,"NOMINA_RECONOCIMIENTO",("pasivo_deducciones",))["pasivo_deducciones"]
        _exigir(liability.tipo==acc.tipo=="PASIVO" and liability.naturaleza==acc.naturaleza=="CREDITO"
            and liability.plan_id==acc.plan_id and liability.pk!=acc.pk,
            "Separe el pasivo del trabajador del ISR por remitir.")
        entry=contabilizar(context=context,origen_tipo="ISR_DIFERIDO_RRHH",origen_id=fact.pk,
            fecha=registro,moneda=o.moneda,concepto=f"ISR documentado {fact.pk} · {periodo}",
            lineas=[{"cuenta":liability,"debito":delta},{"cuenta":acc,"credito":delta}])
        fact.asiento_id=entry.pk
        fact.save(update_fields=("asiento",))
    o.snapshot={**o.snapshot, "retencion_documentada":str(delta), "fiscal":fact.pk,
                "hecho":doc["fecha"], "evento":eventual,"periodo_isr":periodo, "base_adicional":str(base),
                "exento":doc.get("legal_exenta","0.00")}
    o.save(update_fields=["snapshot"])
    auditar(context,fact,"Hecho fiscal sustentado, no es presentación ante DGII.",dict(
        obligacion=o.pk,periodo=periodo,referencia=ref,asiento=fact.asiento_id,huella=fact.huella))
    return fact


@transaction.atomic
def omision(*,context,obligacion,hecho,declaracion,referencia):
    autorizar(context,"nomina.add_evidenciafiscalnomina","nomina.reconocer_obligacion_pago")
    o=ObligacionPagoNomina.objects.select_for_update().get(pk=obligacion.pk,empresa=context.empresa,
        empleado__empresa=context.empresa,origen_tipo="NOMINA",detalle_nomina__nomina__empresa=context.empresa)
    _exigir(o.reconocida_en and not o.pagos.exists() and not fuentes(o) and
            not o.constancias_fiscales.exists() and o.detalle_nomina.nomina.periodo.hasta<=hecho<=timezone.localdate(),
            "La obligación ya tiene expediente o movimientos.")
    data=dict(estado="REQUIERE_RECTIFICAR",fecha=hecho.isoformat(),declaracion=_soporte(declaracion),
              retenido=str(o.detalle_nomina.isr))
    obj=Hecho.objects.create(empresa=context.empresa,empleado=o.empleado,obligacion=o,clase="OMISION",
            periodo=hecho.strftime("%Y-%m"),usuario=context.usuario,referencia=_soporte(referencia),
            datos=data,huella=_firmar(data))
    auditar(context,obj,"Excepción de período declarado. No se reabre el ejercicio.",data)
    return obj


def comprobar_pago(o, fecha):
    registro=fuentes(o,True)
    if registro:
        _exigir(money(registro.datos["adicional"])==o.retencion_documentada and o.snapshot.get("fiscal")==registro.pk,
                "No concilia la retención con su soporte.")
        _exigir(fecha>=date.fromisoformat(registro.datos["registro"]),"Pago anterior al soporte de retención.")
        if registro.datos["evento"]=="DISPONIBLE":
            _exigir(fecha.strftime("%Y-%m")==registro.periodo,"Cambio de período después de la liquidación fiscal.")
    elif (o.retencion_documentada or o.snapshot.get('fiscal') or o.constancias_fiscales.exists() or (o.regalia_id and o.regalia.mejora_acordada>0)
            or (o.detalle_nomina_id and fecha.year>o.detalle_nomina.nomina.periodo.hasta.year)):
        raise ValidationError("Documente el hecho fiscal antes de pagar atrasos o mejoras.")
