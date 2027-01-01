from decimal import Decimal
from django.db.models import Sum, Q
from .models import AsientoContable,LineaAsientoContable

def movimientos_de_libro(empresa, prefijo=""):
    """El original permanece en su fecha; su contrapartida compensa en la suya."""
    return Q(**{prefijo + "estado": "CONTABILIZADO"}) | Q(**{
        prefijo + "estado": "REVERSADO",
        prefijo + "reversion__empresa": empresa,
        prefijo + "reversion__asiento_reversion__empresa": empresa,
        prefijo + "reversion__asiento_reversion__estado__in": ("CONTABILIZADO", "REVERSADO"),
    })


def diario(*,empresa,desde=None,hasta=None,moneda=None,**dimensiones):
 qs=AsientoContable.objects.filter(movimientos_de_libro(empresa), empresa=empresa,
                              diario__empresa=empresa,periodo__empresa=empresa).filter(
     Q(moneda__isnull=True)|Q(moneda__empresa=empresa)
 ).select_related("diario","periodo")
 if desde:qs=qs.filter(fecha__gte=desde)
 if hasta:qs=qs.filter(fecha__lte=hasta)
 if moneda:qs=qs.filter(moneda_id=getattr(moneda,"pk",moneda))
 return [{"id":x.pk,"numero":x.numero,"fecha":str(x.fecha),"concepto":x.concepto,"origen_tipo":x.origen_tipo,"origen_id":x.origen_id,"moneda_id":x.moneda_id,"tasa_cambio":str(x.tasa_cambio),"debito":str(x.total_debito),"credito":str(x.total_credito),"debito_base":str(x.total_debito*x.tasa_cambio),"credito_base":str(x.total_credito*x.tasa_cambio)} for x in qs.order_by("fecha","numero","pk")]
def _dimensiones(qs, dimensiones):
 for codigo,valor in dimensiones.items():
  if valor is not None:qs=qs.filter(**{f"dimensiones__{codigo.upper()}":getattr(valor,"pk",valor)})
 return qs
def mayor(*,empresa,cuenta=None,desde=None,hasta=None,moneda=None,centro=None,proyecto=None,sucursal=None,**extra):
 qs=LineaAsientoContable.objects.filter(movimientos_de_libro(empresa, "asiento__"), asiento__empresa=empresa,cuenta__empresa=empresa,cuenta__plan__empresa=empresa,
                                    asiento__diario__empresa=empresa,asiento__periodo__empresa=empresa).filter(
     Q(asiento__moneda__isnull=True)|Q(asiento__moneda__empresa=empresa)
 ).select_related("cuenta","asiento")
 if cuenta:qs=qs.filter(cuenta__codigo=cuenta)
 cuenta_id=extra.pop("cuenta_id",None)
 if cuenta_id is not None:qs=qs.filter(cuenta_id=cuenta_id)
 if desde:qs=qs.filter(asiento__fecha__gte=desde)
 if hasta:qs=qs.filter(asiento__fecha__lte=hasta)
 if moneda:qs=qs.filter(asiento__moneda_id=getattr(moneda,"pk",moneda))
 qs=_dimensiones(qs,{"CENTRO_COSTO":centro,"PROYECTO":proyecto,"SUCURSAL":sucursal,**extra})
 return [{"asiento_id":x.asiento_id,"asiento":x.asiento.numero,"fecha":str(x.asiento.fecha),"cuenta":x.cuenta.codigo,"nombre":x.cuenta.nombre,"moneda_id":x.asiento.moneda_id,"tasa_cambio":str(x.asiento.tasa_cambio),"dimensiones":x.dimensiones,"debito":str(x.debito),"credito":str(x.credito),"debito_base":str(x.debito*x.asiento.tasa_cambio),"credito_base":str(x.credito*x.asiento.tasa_cambio)} for x in qs.order_by("cuenta__codigo","asiento__fecha","asiento__numero","asiento_id","pk")]
def saldos(*,empresa,desde=None,hasta=None,moneda=None,centro=None,proyecto=None,sucursal=None,**extra):
 qs=LineaAsientoContable.objects.filter(movimientos_de_libro(empresa, "asiento__"), asiento__empresa=empresa,cuenta__empresa=empresa,cuenta__plan__empresa=empresa,
                                    asiento__diario__empresa=empresa,asiento__periodo__empresa=empresa).filter(
     Q(asiento__moneda__isnull=True)|Q(asiento__moneda__empresa=empresa)
 )
 if desde:qs=qs.filter(asiento__fecha__gte=desde)
 if hasta:qs=qs.filter(asiento__fecha__lte=hasta)
 if moneda:qs=qs.filter(asiento__moneda_id=getattr(moneda,"pk",moneda))
 qs=_dimensiones(qs,{"CENTRO_COSTO":centro,"PROYECTO":proyecto,"SUCURSAL":sucursal,**extra})
 return list(qs.values("cuenta__codigo","cuenta__nombre","cuenta__tipo").annotate(debito=Sum("debito"),credito=Sum("credito")).order_by("cuenta__codigo"))
def estado_resultados(**filtros):
 rows=saldos(**filtros);ing=sum((x["credito"]-x["debito"] for x in rows if x["cuenta__tipo"]=="INGRESO"),Decimal(0));gasto=sum((x["debito"]-x["credito"] for x in rows if x["cuenta__tipo"] in {"GASTO","COSTO"}),Decimal(0));return {"ingresos":str(ing),"gastos":str(gasto),"resultado":str(ing-gasto)}
def _resultado(filas):
    return sum(
        (r["credito"] - r["debito"] for r in filas if r["cuenta__tipo"] in ("INGRESO", "GASTO", "COSTO")),
        Decimal(0),
    )


def balance_general(**filtros):
    """Muestra también el resultado no traspasado, sin generar un asiento de cierre."""
    filas = saldos(**filtros)
    totales = {t: Decimal(0) for t in ("activo", "pasivo", "patrimonio")}
    for fila in filas:
        tipo = fila["cuenta__tipo"].lower()
        if tipo in totales:
            saldo = fila["debito"] - fila["credito"]
            totales[tipo] += saldo if tipo == "activo" else -saldo
    # Mantener la clave histórica de las cuentas patrimoniales, sin sumar
    # dos veces importes ya cerrados contra cuentas de resultados.
    totales["resultado"] = _resultado(filas)
    totales["patrimonio_total"] = totales["patrimonio"] + totales["resultado"]
    totales["diferencia"] = totales["activo"] - totales["pasivo"] - totales["patrimonio_total"]
    return {key: str(value) for key, value in totales.items()}
