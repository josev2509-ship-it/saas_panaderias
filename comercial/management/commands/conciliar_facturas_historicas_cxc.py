from django.core.management.base import BaseCommand, CommandError

from comercial.application.legacy_cxc import simular_conciliacion_facturas_historicas
from conduces.models import Empresa


class Command(BaseCommand):
    help="Simula, sin escrituras, la conciliación de facturas históricas con CxC."

    def add_arguments(self,parser):parser.add_argument("--empresa",type=int,required=True)

    def handle(self,*args,**options):
        try:empresa=Empresa.objects.get(pk=options["empresa"])
        except Empresa.DoesNotExist as exc:raise CommandError("Empresa inexistente.") from exc
        resultados=simular_conciliacion_facturas_historicas(empresa=empresa)
        self.stdout.write("factura_id\tncf\ttotal\tsaldo_propuesto\testado\tmotivo")
        for x in resultados:self.stdout.write(f"{x.factura_id}\t{x.ncf}\t{x.total}\t{x.saldo_propuesto if x.saldo_propuesto is not None else ''}\t{x.estado}\t{x.motivo}")
        estados={}
        for x in resultados:estados[x.estado]=estados.get(x.estado,0)+1
        self.stdout.write("Resumen: "+", ".join(f"{k}={v}" for k,v in sorted(estados.items())))
        self.stdout.write(self.style.SUCCESS(f"Simulación completada: detectadas={len(resultados)}. No se modificaron datos."))
