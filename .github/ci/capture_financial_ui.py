"""Capturas del contenido real de seis vistas/secciones, en dos tamaños."""
import hashlib
import json
import os
from pathlib import Path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "panaderia_saas.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client
from playwright.sync_api import expect, sync_playwright

from comercial.models import CuentaPorCobrar, FacturaVenta, NotaCreditoVenta, NotaDebitoVenta


user = get_user_model().objects.get(username="ci-ui")
factura = FacturaVenta.objects.select_related("empresa").get(
    numero="CI-FAC-0001", empresa__usuario=user,
)
cuenta = CuentaPorCobrar.objects.get(empresa=factura.empresa, factura=factura)
cesion = cuenta.cesion_factoring
notas = [
    NotaCreditoVenta.objects.get(empresa=factura.empresa, factura=factura),
    NotaDebitoVenta.objects.get(empresa=factura.empresa, factura=factura),
]
assert all(nota.ncf and nota.estado == "EMITIDA" for nota in notas)

client = Client()
client.force_login(user)
cookie_name = settings.SESSION_COOKIE_NAME
session_cookie = client.cookies[cookie_name].value
base = "http://127.0.0.1:8000"
detalle_path = f"/comercial/o2c/finanzas/facturas/{factura.pk}/"
pages = {
    "historial-facturas": "/comercial/o2c/facturas/",
    "cuentas-por-cobrar": "/comercial/o2c/cxc/",
    "detalle-financiero": detalle_path,
    "registro-cobro": detalle_path,
    "notas-nc-nd": "/comercial/o2c/finanzas/notas/",
    "factoring": detalle_path,
}
viewports = {"desktop": {"width": 1440, "height": 1000}, "mobile": {"width": 390, "height": 844}}
output = Path("artifacts/gestion-financiera")
evidence = []


def check_screen(page, name):
    """Verifica la pantalla esperada y devuelve una sección cuando procede."""
    if name == "historial-facturas":
        expect(page.get_by_role("heading", name="Facturas", exact=True)).to_be_visible()
        row = page.locator("tbody tr").filter(has_text=factura.numero)
        expect(row).to_have_count(1)
        expect(row.get_by_role("link", name="Detalle financiero", exact=True)).to_be_visible()
    elif name == "cuentas-por-cobrar":
        expect(page.get_by_role("heading", name="Cuentas por cobrar", exact=True)).to_be_visible()
        row = page.locator("tbody tr").filter(has_text=factura.numero)
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Cliente demostración CI")
    elif name == "notas-nc-nd":
        expect(page.get_by_role("heading", name="Notas de Crédito y Débito", exact=True)).to_be_visible()
        for nota in notas:
            row = page.locator("tbody tr").filter(has_text=nota.ncf)
            expect(row).to_have_count(1)
            expect(row).to_contain_text(nota.numero)
            expect(row).to_contain_text(factura.numero)
    else:
        expect(page.get_by_role("heading", name=f"Factura {factura.numero}", exact=True)).to_be_visible()
        if name == "detalle-financiero":
            expect(page.locator('[aria-label="Resumen financiero"]')).to_be_visible()
        elif name == "registro-cobro":
            section = page.locator("#registrar-cobro")
            expect(section).to_be_visible()
            for selector in ('input[name="monto"]', 'select[name="metodo"]', 'input[name="referencia"]'):
                expect(section.locator(selector)).to_be_visible()
            expect(section.get_by_role("button", name="Registrar y aplicar", exact=True)).to_be_visible()
            return section
        elif name == "factoring":
            section = page.locator("section.card").filter(
                has=page.get_by_role("heading", name=f"Factoring {cesion.numero}", exact=True)
            )
            expect(section).to_have_count(1)
            expect(section).to_be_visible()
            expect(section).to_contain_text("Factor CI")
            for selector in (
                'select[name="tipo"]', 'input[name="monto"]',
                'input[name="fecha_efectiva"]', 'input[name="referencia"]',
                'input[name="observaciones"]',
            ):
                expect(section.locator(selector)).to_be_visible()
            expect(section.get_by_role("button", name="Registrar movimiento", exact=True)).to_be_visible()
            return section
    return None


with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    for mode, viewport in viewports.items():
        context = browser.new_context(viewport=viewport)
        context.add_cookies([{"name": cookie_name, "value": session_cookie, "url": base}])
        page = context.new_page()
        for name, path in pages.items():
            response = page.goto(base + path, wait_until="networkidle")
            assert response is not None and response.status == 200, (
                name, response.status if response else None,
            )
            expect(page).to_have_url(base + path)
            section = check_screen(page, name)
            target = output / mode / f"{name}.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            if section is None:
                page.screenshot(path=str(target), full_page=True, animations="disabled")
            else:
                # La captura del elemento distingue cobro/factoring del detalle completo.
                # No se envía ningún formulario.
                section.screenshot(path=str(target), animations="disabled")
            evidence.append({
                "name": name,
                "mode": mode,
                "viewport": viewport,
                "url": page.url,
                "capture": "section" if section is not None else "full_page",
                "file": str(target.relative_to(output)),
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            })
        context.close()
    browser.close()

assert len(evidence) == 12
for mode in viewports:
    hashes = {item["name"]: item["sha256"] for item in evidence if item["mode"] == mode}
    assert hashes["detalle-financiero"] != hashes["registro-cobro"], mode
(output / "manifest.json").write_text(
    json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
)
print(f"UI_SCREENSHOTS={len(evidence)}")
print("UI_EXPECTED_SCREENS=OK")
