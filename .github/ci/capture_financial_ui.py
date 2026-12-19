import os
from pathlib import Path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "panaderia_saas.settings")

import django

django.setup()

from django.contrib.auth import get_user_model
from django.test import Client
from playwright.sync_api import sync_playwright

from comercial.models import CuentaPorCobrar, FacturaVenta


user = get_user_model().objects.get(username="ci-ui")
factura = FacturaVenta.objects.get(numero="CI-FAC-0001")
cuenta = CuentaPorCobrar.objects.get(factura=factura)
client = Client()
client.force_login(user)
session_cookie = client.cookies["sessionid"].value
base = "http://127.0.0.1:8000"
pages = {
    "historial-facturas": "/comercial/o2c/facturas/",
    "cuentas-por-cobrar": "/comercial/o2c/cxc/",
    "detalle-financiero": f"/comercial/o2c/finanzas/facturas/{factura.pk}/",
    "registro-cobro": f"/comercial/o2c/finanzas/facturas/{factura.pk}/",
    "notas-nc-nd": "/comercial/o2c/finanzas/notas/",
    "factoring": f"/comercial/o2c/finanzas/cxc/{cuenta.pk}/",
}
viewports = {"desktop": {"width": 1440, "height": 1000}, "mobile": {"width": 390, "height": 844}}
output = Path("artifacts/gestion-financiera")

with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    for mode, viewport in viewports.items():
        context = browser.new_context(viewport=viewport)
        context.add_cookies([{"name": "sessionid", "value": session_cookie, "url": base}])
        page = context.new_page()
        for name, path in pages.items():
            response = page.goto(base + path, wait_until="networkidle")
            assert response is not None and response.status < 400, (name, response.status if response else None)
            assert "Server Error" not in page.title()
            target = output / mode / f"{name}.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(target), full_page=True)
        context.close()
    browser.close()

print("UI_SCREENSHOTS=12")
