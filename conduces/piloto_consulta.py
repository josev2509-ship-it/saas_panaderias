"""Perímetro HTTP optativo. Restringe una identidad; no sustituye permisos ni tenant."""
import re

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import HttpResponseRedirect
from django.urls import Resolver404, resolve, reverse
from django.utils.cache import add_never_cache_headers

from .models import PerfilUsuario
from .subscription_service import estado_acceso_modulo_request
from .tenant_context import contexto_soporte_activo, es_soporte_sastre, obtener_empresa_request


# Sólo endpoints de consulta revisados. No se admite automáticamente cualquier GET.
_CXC = {"q", "estado", "saldo", "desde", "hasta", "page"}
_NOTAS = {"q", "factura", "cliente", "desde", "hasta", "tipo", "comprobante", "modalidad", "estado", "page"}
_CONSULTAS = {
    "facturacion": set(),
    "comercial:cxc_lista": _CXC,
    "comercial:cxc_detalle": set(),
    "comercial:factura_financiera": set(),
    "comercial:notas_historial": _NOTAS,
    "comercial:notas_lista": _NOTAS,
    "comercial:nota_detalle": set(),
    "comercial:nota_pdf": set(),
    "comercial:nota_pdf_descargar": set(),
}
_LECTURAS = (
    "comercial.view_facturaventa",
    "comercial.view_cuentaporcobrar",
    "comercial.view_notacreditoventa",
    "comercial.view_notadebitoventa",
)


def _comprobar_acceso(request, saas_id, operativa_id):
    usuario = request.user
    if (
        usuario.is_staff or es_soporte_sastre(usuario) or contexto_soporte_activo(request)
        or request.session.get("empresa_id", saas_id) != saas_id
    ):
        raise PermissionDenied
    empresa = obtener_empresa_request(request, permitir_soporte=False)
    if not empresa or empresa.pk != operativa_id or not empresa.activa or not empresa.modulo_facturacion:
        raise PermissionDenied
    if not PerfilUsuario.objects.filter(
        user=usuario, activo=True, rol="admin_empresa", empresa_id=saas_id,
        empresa__activa=True, empresa__empresa_operativa_id=operativa_id,
    ).exists():
        raise PermissionDenied
    suscripcion, modulo = estado_acceso_modulo_request(request, empresa, "modulo_facturacion")
    if not suscripcion or not modulo:
        raise PermissionDenied
    if not usuario.has_perms(_LECTURAS):
        raise PermissionDenied


class PilotoConsultaMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        valor = settings.SASTRE_PILOTO_CONSULTA
        if valor and not re.fullmatch(r"[1-9][0-9]{0,18}:[1-9][0-9]{0,18}:[1-9][0-9]{0,18}", valor):
            raise ImproperlyConfigured("Piloto inválido: se requiere usuario:empresa_saas:empresa_operativa.")
        self.destino = tuple(map(int, valor.split(":"))) if valor else None

    def __call__(self, request):
        if not self.destino or not request.user.is_authenticated or request.user.pk != self.destino[0]:
            return self.get_response(request)

        try:
            ruta = resolve(request.path_info)
        except Resolver404:
            raise PermissionDenied
        nombre = ruta.view_name
        if nombre == "logout_usuario" and request.method in ("GET", "POST") and request.path_info == reverse(nombre):
            return self.get_response(request)
        if (
            request.method not in ("GET", "HEAD")
            or request.META.get("CONTENT_LENGTH") not in (None, "", "0")
            or request.META.get("HTTP_TRANSFER_ENCODING")
            or request.headers.get("X-HTTP-Method-Override")
            or nombre not in (*_CONSULTAS, "inicio")
            or request.path_info != reverse(nombre, kwargs=ruta.captured_kwargs)
            or set(request.GET) - _CONSULTAS.get(nombre, set())
        ):
            raise PermissionDenied
        _comprobar_acceso(request, *self.destino[1:])
        request.piloto_consulta = True
        if nombre == "inicio":
            return HttpResponseRedirect(reverse("facturacion"))
        response = self.get_response(request)
        add_never_cache_headers(response)
        return response
