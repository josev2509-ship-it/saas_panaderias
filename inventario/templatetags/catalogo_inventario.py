"""Consulta del catálogo, con la misma empresa efectiva que el encabezado."""
from django import template
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Prefetch

from inventario.models import ProductoInventario, RecetaProduccion

register = template.Library()


@register.simple_tag(takes_context=True)
def pagina_catalogo(context):
    request = context["request"]
    empresa = context.get("empresa")
    if not empresa or not empresa.activa:
        raise PermissionDenied
    vista = request.GET.get("vista", "todos")
    if vista not in {"todos", "materias", "terminados"}:
        vista = "todos"
    recetas = RecetaProduccion.objects.filter(empresa=empresa).order_by("-version", "-pk")
    productos = ProductoInventario.objects.filter(empresa=empresa).prefetch_related(
        Prefetch("recetas_produccion", queryset=recetas, to_attr="recetas_catalogo")
    )
    if vista == "materias":
        productos = productos.filter(tipo="materia_prima")
    elif vista == "terminados":
        productos = productos.filter(tipo="producto_terminado")
    q = request.GET.get("q", "").strip()
    if q:
        productos = productos.filter(models.Q(codigo__icontains=q) | models.Q(nombre__icontains=q))
    productos = productos.order_by("tipo", "nombre", "pk")

    # Pedir una fila de más evita consultar COUNT o permisos por cada artículo.
    raw = request.GET.get("page", "")
    pagina = max(1, int(raw)) if raw.isdecimal() and len(raw) <= 8 else 1
    offset = (pagina - 1) * 40
    filas = list(productos[offset:offset + 41])
    return {
        "productos": filas[:40],
        "anterior": pagina - 1 if pagina > 1 else None,
        "siguiente": pagina + 1 if len(filas) > 40 else None,
        "q": request.GET.get("q", "").strip(),
        "vista": vista,
    }
