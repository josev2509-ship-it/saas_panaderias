"""Enlace entre una salida ya documentada, el reingreso RRHH y nómina."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from rrhh.models import ContratoEmpleado, Empleado, ReingresoEmpleado, SalidaEmpleado

from .capital import autorizar, auditar
from .models import DetalleNominaEmpleado, PoliticaReingreso


@transaction.atomic
def habilitar_reingreso(*, context, episodio, contrato, soporte, continuidad):
    autorizar(context, "nomina.add_politicareingreso", "rrhh.change_empleado", "nomina.change_nomina")
    empresa = context.empresa
    ep = ReingresoEmpleado.objects.select_for_update().get(pk=episodio.pk, empresa=empresa, empleado__empresa=empresa)
    emp = Empleado.objects.select_for_update().get(pk=ep.empleado_id, empresa=empresa)
    left = SalidaEmpleado.objects.select_for_update().get(empresa=empresa, empleado=emp)
    new = ContratoEmpleado.objects.select_for_update().get(pk=contrato.pk, empresa=empresa, empleado=emp)
    before = PoliticaReingreso.objects.filter(episodio=ep, empresa=empresa).first()
    if before:
        if (before.contrato_id,before.soporte,before.continuidad)!=(new.pk,soporte.strip(),continuidad):
            raise ValidationError("El episodio ya tiene una determinación registrada.")
        return before
    if not 5<=len(soporte.strip())<=96 or continuidad not in ("CONTINUA","SEPARADA","PENDIENTE"):
        raise ValidationError("Documente la resolución de antigüedad o deje pendiente su dictamen.")
    if (emp.estado!="ACTIVO" or left.estado not in ("CERRADA","APROBADA","PROCESADA","REGISTRADA") or ep.salario<=0
            or not left.ultima_fecha_laborada<=left.fecha_salida<ep.fecha_reingreso==emp.fecha_ingreso==new.inicio
            or ep.salario!=new.salario or emp.salario!=ep.salario or new.estado!="ACTIVO" or not new.firmado
            or new.tipo!=ep.tipo_contrato or emp.puesto_id!=ep.puesto_id
            or emp.departamento_id!=ep.departamento_id or emp.centro_id!=ep.centro_id or new.puesto_id!=ep.puesto_id
            or any(getattr(ep,k).empresa_id!=empresa.pk for k in ("puesto","departamento","centro"))
            or ReingresoEmpleado.objects.filter(empresa=empresa,empleado=emp).exclude(pk=ep.pk).exists()):
        raise ValidationError("Salida, contrato y reingreso registrado por RRHH deben ser coherentes.")
    antiguos=ContratoEmpleado.objects.select_for_update().filter(empresa=empresa,empleado=emp).exclude(
        pk=new.pk).exclude(estado__in=("BORRADOR","ANULADO","CANCELADO"))
    if antiguos.filter(Q(fin__isnull=True)|Q(fin__gt=left.fecha_salida)).exists() or not antiguos.filter(
            fin=left.ultima_fecha_laborada).exists():
        raise ValidationError("Identifique el último contrato y cierre solapamientos primero.")
    detalles=DetalleNominaEmpleado.objects.filter(empleado=emp,nomina__empresa=empresa,
        nomina__periodo__naturaleza="ORDINARIA").exclude(nomina__estado__in=("ANULADA","REVERSADA"))
    if detalles.filter(nomina__periodo__hasta__gt=left.ultima_fecha_laborada).exists():
        raise ValidationError("Existen días posteriores ya calculados; revise el cierre.")
    datos=dict(salida=left.pk, contratos=list(antiguos.order_by("pk").values("id","inicio","fin","salario")),
               detalles=list(detalles.order_by("pk").values_list("pk",flat=True)))
    obj=PoliticaReingreso.objects.create(empresa=empresa, episodio=ep, contrato=new, inicio=new.inicio,
        salida_anterior=left.fecha_salida, salario=new.salario, usuario=context.usuario, soporte=soporte.strip(),
        continuidad=continuidad, nativos_previos=dict(datos,contratos=[{k:str(v) for k,v in a.items()} for a in datos["contratos"]]))
    auditar(context,obj,"Enlace laboral sin reliquidar prestaciones.",dict(episodio=ep.pk,soporte=obj.soporte,
            contrato=new.pk,continuidad=continuidad,anteriores=datos["detalles"]))
    return obj


def vigente(emp, salida, periodo):
    if not salida or salida.fecha_salida > periodo.hasta:
        return None
    act = PoliticaReingreso.objects.select_related("contrato","episodio").filter(
        empresa=emp.empresa,episodio__empleado=emp,episodio__empresa=emp.empresa,contrato__empleado=emp,
        contrato__empresa=emp.empresa,contrato__estado="ACTIVO",salida_anterior=salida.fecha_salida,
        inicio=emp.fecha_ingreso,inicio__lte=periodo.desde,salario=emp.salario).first()
    if not act or act.episodio.fecha_reingreso!=act.inicio or act.contrato.inicio!=act.inicio or (
        act.contrato.fin and act.contrato.fin<periodo.hasta):
        raise ValidationError("La salida laboral afecta el período; confirme episodio y fechas sin fracciones.")
    return act


def tramo(emp, periodo):
    if periodo.quincena!=2 or not periodo.ciclo or not periodo.ciclo < emp.fecha_ingreso == periodo.desde:
        return None
    control=vigente(emp, SalidaEmpleado.objects.filter(empresa=emp.empresa,empleado=emp).first(),periodo)
    if not control:
        return None
    prev=DetalleNominaEmpleado.objects.select_for_update(of=("self",)).filter(
        nomina__empresa=emp.empresa,empleado=emp,nomina__periodo__ciclo=periodo.ciclo,
        nomina__periodo__naturaleza="ORDINARIA",nomina__periodo__quincena=1,
        nomina__periodo__hasta__lte=control.salida_anterior,nomina__estado__in=("APROBADA","CERRADA","PAGADA"))
    if prev.count()!=1 or prev.get().pk not in control.nativos_previos["detalles"]:
        raise ValidationError("Reingreso de Q2: falta la primera quincena efectiva del episodio anterior.")
    return control, prev.get()
