import argparse
import json
import os
from pathlib import Path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "panaderia_saas.settings")

import django

django.setup()

from django.db import connection
from django.db.migrations.executor import MigrationExecutor


SNAPSHOT = Path("/tmp/sastre-upgrade-snapshot.json")
OLD_TARGET = [("comercial", "0016_notacreditoventa_pdf_generado_en_and_more")]


def historical_apps(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def prepare():
    apps = historical_apps(OLD_TARGET)
    User = apps.get_model("auth", "User")
    Empresa = apps.get_model("conduces", "Empresa")
    Moneda = apps.get_model("catalogos", "Moneda")
    MonedaEmpresa = apps.get_model("catalogos", "MonedaEmpresa")
    Cliente = apps.get_model("comercial", "Cliente")
    FacturaVenta = apps.get_model("comercial", "FacturaVenta")
    Cuenta = apps.get_model("comercial", "CuentaPorCobrar")
    user = User.objects.create(username="upgrade-ci", email="upgrade@example.invalid", is_active=True)
    empresa = Empresa.objects.create(usuario_id=user.pk, nombre="Upgrade sintético")
    moneda = Moneda.objects.create(codigo="UPG", nombre="Moneda upgrade", simbolo="U")
    me = MonedaEmpresa.objects.create(empresa_id=empresa.pk, moneda_id=moneda.pk, es_base=True)
    cliente = Cliente.objects.create(empresa_id=empresa.pk, codigo="UPG", tipo_cliente="PRIVADO", nombre_comercial="Cliente upgrade", condicion_pago="CREDITO", moneda_comercial_id=me.pk, creado_por_id=user.pk)
    from datetime import date
    factura = FacturaVenta.objects.create(empresa_id=empresa.pk, numero="UPG-001", cliente_id=cliente.pk, moneda_id=me.pk, fecha=date.today(), vence_el=date.today(), estado="EMITIDA", subtotal=321, total=321, creado_por_id=user.pk)
    cuenta = Cuenta.objects.create(empresa_id=empresa.pk, factura_id=factura.pk, cliente_id=cliente.pk, moneda_id=me.pk, fecha_emision=date.today(), fecha_vencimiento=date.today(), monto_original=321, saldo=321, creado_por_id=user.pk)
    SNAPSHOT.write_text(json.dumps({"empresa": empresa.pk, "factura": factura.pk, "cuenta": cuenta.pk, "total": "321.00"}))
    print("PRE_0017_FIXTURE=OK")


def upgrade_and_verify():
    snapshot = json.loads(SNAPSHOT.read_text())
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    from comercial.models import CuentaPorCobrar, FacturaVenta
    factura = FacturaVenta.objects.get(pk=snapshot["factura"], empresa_id=snapshot["empresa"])
    cuenta = CuentaPorCobrar.objects.get(pk=snapshot["cuenta"], empresa_id=snapshot["empresa"])
    assert str(factura.total) == snapshot["total"]
    assert str(cuenta.saldo) == snapshot["total"]
    assert cuenta.factura_id == factura.pk and cuenta.factura_historica_id is None
    assert cuenta.cliente_nombre == "" and cuenta.requiere_revision is False
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM django_migrations WHERE app='comercial' AND name IN ('0017_cesionfactoring_base_anticipo_and_more','0018_cuentaporcobrar_cliente_nombre_and_more','0019_alter_cuentaporcobrar_fecha_vencimiento')")
        assert cursor.fetchone()[0] == 3
    print("UPGRADE_0016_TO_0019_PRESERVES_HISTORY=OK")


parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=["prepare", "upgrade-and-verify"])
args = parser.parse_args()
prepare() if args.mode == "prepare" else upgrade_and_verify()
