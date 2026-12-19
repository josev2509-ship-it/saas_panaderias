"""Datos sintéticos para la evidencia visual de PostgreSQL CI."""
import os
from datetime import timedelta
from decimal import Decimal

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "panaderia_saas.settings")

import django

django.setup()

from django.contrib.auth.models import User
from django.db import connection, transaction
from django.utils import timezone

from catalogos.models import Moneda, MonedaEmpresa
from comercial.application.o2c_full import emitir_factura, emitir_nota_venta, solicitar_factoring
from comercial.models import Cliente, CuentaPorCobrar, DetalleFacturaVenta, FacturaVenta
from conduces.models import ComprobanteFiscal, Empresa
from core.application.operation_context import OperationContext


@transaction.atomic
def seed_visual_fixture():
    # El workflow usa esta base local y desechable; no sembrar otros destinos.
    if (
        connection.vendor != "postgresql"
        or connection.settings_dict["NAME"] != "sastre_ci"
        or connection.settings_dict["HOST"] not in {"127.0.0.1", "localhost"}
    ):
        raise RuntimeError("El fixture visual requiere PostgreSQL CI local: sastre_ci.")

    hoy = timezone.localdate()
    user = User.objects.create_superuser("ci-ui", "ci-ui@example.invalid", "ci-ui-password")
    empresa = Empresa.objects.create(usuario=user, nombre="SASTRE CI Visual")
    moneda = Moneda.objects.create(codigo="VIS", nombre="Peso visual", simbolo="RD$")
    moneda_empresa = MonedaEmpresa.objects.create(empresa=empresa, moneda=moneda, es_base=True)
    cliente = Cliente.objects.create(
        empresa=empresa,
        codigo="CI-VIS",
        tipo_cliente=Cliente.Tipo.CLIENTE_PRIVADO,
        nombre_comercial="Cliente demostración CI",
        rnc_cedula="101000001",
        condicion_pago=Cliente.CondicionPago.CREDITO,
        moneda_comercial=moneda_empresa,
        creado_por=user,
    )
    factura = FacturaVenta.objects.create(
        empresa=empresa,
        numero="CI-FAC-0001",
        cliente=cliente,
        moneda=moneda_empresa,
        fecha=hoy,
        vence_el=hoy,
        estado="BORRADOR",
        ncf="B0100000001",
        subtotal=Decimal("1000"),
        total=Decimal("1000"),
        creado_por=user,
    )
    detalle = DetalleFacturaVenta.objects.create(
        factura=factura,
        descripcion="Producto de demostración CI",
        cantidad=Decimal("40"),
        precio=Decimal("25"),
        impuesto=Decimal("0"),
        total=Decimal("1000"),
    )

    def contexto(clave):
        return OperationContext(empresa=empresa, usuario=user, clave_idempotente=clave)

    factura = emitir_factura(context=contexto("ci-ui-invoice"), pk=factura.pk)
    cuenta = CuentaPorCobrar.objects.get(empresa=empresa, factura=factura)
    comprobante_nc = ComprobanteFiscal.objects.create(
        empresa=empresa, tipo="B04", ncf="B0400000001",
        fecha_validez=hoy + timedelta(days=30), usado=False,
    )
    comprobante_nd = ComprobanteFiscal.objects.create(
        empresa=empresa, tipo="B03", ncf="B0300000001",
        fecha_validez=hoy + timedelta(days=30), usado=False,
    )
    # Los servicios reservan las instancias de comprobante y registran sus movimientos.
    # Las notas deben emitirse antes de crear una cesión de factoring activa.
    nota_credito = emitir_nota_venta(
        context=contexto("ci-ui-credit"),
        tipo="CREDITO",
        factura_id=factura.pk,
        motivo="Ajuste sintético de crédito CI",
        modalidad="COMERCIAL",
        lineas=[{"detalle_id": detalle.pk, "cantidad": "4"}],
    )
    nota_debito = emitir_nota_venta(
        context=contexto("ci-ui-debit"),
        tipo="DEBITO",
        factura_id=factura.pk,
        motivo="Ajuste sintético de débito CI",
        modalidad="COMERCIAL",
        lineas=[{"detalle_id": detalle.pk, "cantidad": "1"}],
    )
    cesion = solicitar_factoring(
        context=contexto("ci-ui-factor"),
        cuenta_id=cuenta.pk,
        factor="Factor CI",
        monto=Decimal("500"),
        porcentaje=Decimal("80"),
    )

    cuenta.refresh_from_db()
    factura.refresh_from_db()
    comprobante_nc.refresh_from_db()
    comprobante_nd.refresh_from_db()
    assert factura.total == Decimal("1000")
    assert cuenta.saldo == Decimal("925")
    assert nota_credito.total == Decimal("100")
    assert nota_debito.total == Decimal("25")
    assert nota_credito.comprobante_id == comprobante_nc.pk
    assert nota_debito.comprobante_id == comprobante_nd.pk
    assert nota_credito.ncf == comprobante_nc.ncf
    assert nota_debito.ncf == comprobante_nd.ncf
    assert nota_credito.ncf_modificado == factura.ncf
    assert nota_debito.ncf_modificado == factura.ncf
    assert comprobante_nc.usado and comprobante_nd.usado
    assert comprobante_nc.fecha_uso == hoy and comprobante_nd.fecha_uso == hoy
    assert cesion.monto_cedido == Decimal("500")
    assert cesion.monto_anticipo_acordado == Decimal("400")
    assert cesion.neto_recibido == Decimal("0")
    assert not cuenta.aplicaciones.exists()
    assert list(
        cuenta.movimientos.order_by("pk").values_list(
            "tipo", "monto", "saldo_anterior", "saldo_posterior"
        )
    ) == [
        ("CARGO", Decimal("1000"), Decimal("0"), Decimal("1000")),
        ("NOTA_CREDITO", Decimal("100"), Decimal("1000"), Decimal("900")),
        ("NOTA_DEBITO", Decimal("25"), Decimal("900"), Decimal("925")),
    ]
    return factura.pk, cuenta.pk


if __name__ == "__main__":
    factura_id, cuenta_id = seed_visual_fixture()
    print(f"UI_FIXTURE factura={factura_id} cuenta={cuenta_id}")
    print("UI_FIXTURE_COHERENCE=OK")
