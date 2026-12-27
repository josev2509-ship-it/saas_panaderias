from io import BytesIO
from django.utils import timezone

from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import Table, TableStyle, Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from django.db.models import Sum, Prefetch
from django.db.models import Sum
from decimal import Decimal

from decimal import Decimal, InvalidOperation, ROUND_CEILING
from django.shortcuts import render, redirect, get_object_or_404

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.db import models, transaction
from django.http import HttpResponse
from django.contrib import messages
from core.application.operation_context import OperationContext
from core.application.request_idempotency import resolve_idempotency_context
from .engine import InventoryEngine, cantidad_con_signo
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied

from openpyxl import Workbook, load_workbook

from conduces.models import MenuDiario, CentroEducativo

from django.db.models import Sum
from reportlab.platypus import Table, TableStyle
from reportlab.lib import colors
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter

from .models import (
    ProyeccionConsumoDiario,
    DetalleConsumoProduccion,
)


def _movimiento_desde_vista(request, *, empresa, producto, tipo, cantidad,
                            referencia="", observacion="", **kwargs):
    operation = f"inventario.views.{tipo}"
    context = OperationContext(
        empresa=empresa, usuario=request.user, request=request,
        observaciones=observacion,
        **resolve_idempotency_context(
            request, operation=operation, reference=referencia,
            metadata={"product_id": producto.pk},
        ),
    )
    return InventoryEngine.apply_movement(
        context=context, producto=producto, tipo=tipo, cantidad=cantidad,
        referencia=referencia,
    )


def _bloquear_mutacion_orden_legada(view_func):
    """Mantiene URLs históricas sin permitir nuevas mutaciones del flujo legado."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login
            return redirect_to_login(request.get_full_path())
        return render(request, "inventario/orden_compra_legada_bloqueada.html", status=403)
    wrapper.__name__ = view_func.__name__
    wrapper.__doc__ = view_func.__doc__
    return wrapper

from .models import (
    ProductoInventario,
    ProductoProduccion,
    Receta,
    DetalleReceta,
    MovimientoInventario,
    PrestamoMateriaPrima,
    OrdenCompra,
    DetalleOrdenCompra,
    ProduccionProgramada,
)


def obtener_empresa_usuario(request):
    """
    Resuelve la empresa operativa usando el contexto
    multiempresa central de SASTRE.
    """
    from conduces.tenant_context import obtener_empresa_request

    return obtener_empresa_request(
        request,
        permitir_soporte=True,
    )


def convertir_decimal(valor, defecto="0"):
    if valor is None or valor == "":
        return Decimal(defecto)

    try:
        valor_limpio = str(valor).strip()
        valor_limpio = valor_limpio.replace("RD$", "")
        valor_limpio = valor_limpio.replace("$", "")
        valor_limpio = valor_limpio.replace("%", "")
        valor_limpio = valor_limpio.replace(",", "")
        return Decimal(valor_limpio)
    except (InvalidOperation, ValueError):
        return Decimal(defecto)


def convertir_itbis(valor):
    itbis = convertir_decimal(valor, "0")

    if itbis > 0 and itbis < 1:
        itbis = itbis * 100

    return itbis


def normalizar_texto(texto):
    return str(texto or "").strip().lower()


def buscar_receta_por_producto(empresa, producto_menu):
    producto_menu = normalizar_texto(producto_menu)

    if not producto_menu:
        return None

    receta = Receta.objects.filter(
        empresa=empresa,
        activa=True,
        producto__nombre__icontains=producto_menu
    ).first()

    if receta:
        return receta

    receta = Receta.objects.filter(
        empresa=empresa,
        activa=True,
        nombre__icontains=producto_menu
    ).first()

    if receta:
        return receta

    if "muffin" in producto_menu or "mufin" in producto_menu or "bizcocho" in producto_menu:
        return Receta.objects.filter(
            empresa=empresa,
            activa=True,
            producto__tipo="bizcocho"
        ).first()

    if "galleta" in producto_menu:
        return Receta.objects.filter(
            empresa=empresa,
            activa=True,
            producto__tipo="galleta"
        ).first()

    if "zanahoria" in producto_menu and "pan" in producto_menu:
        return Receta.objects.filter(
            empresa=empresa,
            activa=True,
            producto__tipo="pan_vegetales"
        ).first()

    if "pan" in producto_menu:
        return Receta.objects.filter(
            empresa=empresa,
            activa=True,
            producto__tipo="pan"
        ).first()

    return None


def cantidad_empaques_sugeridos(cantidad_faltante, cantidad_por_empaque):
    cantidad_faltante = Decimal(cantidad_faltante or 0)
    cantidad_por_empaque = Decimal(cantidad_por_empaque or 1)

    if cantidad_faltante <= 0:
        return Decimal("0")

    if cantidad_por_empaque <= 0:
        cantidad_por_empaque = Decimal("1")

    return (cantidad_faltante / cantidad_por_empaque).to_integral_value(
        rounding=ROUND_CEILING
    )


# =====================================================
# DASHBOARD
# =====================================================

# =====================================================
# DASHBOARD
# =====================================================

def generar_proyeccion_automatica_empresa(empresa, usuario=None):
    hoy = timezone.localdate()

    menus = MenuDiario.objects.filter(
        empresa=empresa,
        fecha__gte=hoy
    ).order_by("fecha")

    if not menus.exists():
        return

    fecha_fin = menus.last().fecha

    centros = CentroEducativo.objects.filter(
        empresa=empresa
    )

    total_raciones = sum(
        Decimal(centro.matricula or 0)
        for centro in centros
    )

    if total_raciones <= 0:
        return

    ProyeccionConsumoDiario.objects.filter(
        empresa=empresa,
        fecha__range=[hoy, fecha_fin]
    ).delete()

    for menu in menus:
        receta = buscar_receta_por_producto(
            empresa,
            menu.producto
        )

        if not receta:
            continue

        if not receta.rendimiento_unidades:
            continue

        for detalle in receta.detalles.all():
            cantidad_por_racion = (
                Decimal(detalle.cantidad or 0)
                / Decimal(receta.rendimiento_unidades or 1)
            )

            cantidad_total = cantidad_por_racion * total_raciones

            if receta.porcentaje_variacion:
                cantidad_total = cantidad_total * (
                    Decimal("1")
                    + (Decimal(receta.porcentaje_variacion or 0) / Decimal("100"))
                )

            ProyeccionConsumoDiario.objects.update_or_create(
                empresa=empresa,
                fecha=menu.fecha,
                producto_menu=menu.producto,
                materia_prima=detalle.materia_prima,
                defaults={
                    "receta": receta,
                    "raciones": total_raciones,
                    "cantidad_proyectada": cantidad_total,
                    "generado_por": usuario,
                }
            )


@login_required
def dashboard_inventario(request):
    empresa = obtener_empresa_usuario(request)

    if empresa:
        generar_proyeccion_automatica_empresa(
            empresa=empresa,
            usuario=request.user
        )

    productos = (
        ProductoInventario.objects.filter(
            empresa=empresa,
            activo=True
        )
        if empresa
        else ProductoInventario.objects.none()
    )

    total_productos = productos.count()

    productos_bajo_minimo_qs = productos.filter(
        stock_actual__lte=models.F("stock_minimo")
    )

    valor_total = sum(
        producto.valor_actual()
        for producto in productos
    )

    hoy = timezone.localdate()

    proyecciones = (
        ProyeccionConsumoDiario.objects
        .filter(
            empresa=empresa,
            fecha__gte=hoy
        )
        .order_by("fecha")
        if empresa
        else ProyeccionConsumoDiario.objects.none()
    )

    stock_virtual = {
        producto.id: Decimal(producto.stock_actual or 0)
        for producto in productos
    }

    fecha_disponible_hasta = None
    fecha_alerta_compra = None
    dias_estimados_produccion = 0
    producto_limitante = None

    fechas = proyecciones.values_list(
        "fecha",
        flat=True
    ).distinct()

    for fecha in fechas:
        consumos_dia = proyecciones.filter(
    fecha=fecha,
    materia_prima__afecta_produccion=True
)

        puede_producir = True

        for consumo in consumos_dia:
            producto_id = consumo.materia_prima_id
            cantidad = Decimal(consumo.cantidad_proyectada or 0)

            disponible = stock_virtual.get(
                producto_id,
                Decimal("0")
            )

            if disponible < cantidad:
                puede_producir = False
                producto_limitante = consumo.materia_prima
                break

        if not puede_producir:
            break

        for consumo in consumos_dia:
            producto_id = consumo.materia_prima_id
            cantidad = Decimal(consumo.cantidad_proyectada or 0)

            stock_virtual[producto_id] = (
                stock_virtual.get(producto_id, Decimal("0"))
                - cantidad
            )

        fecha_disponible_hasta = fecha
        dias_estimados_produccion += 1

    if fecha_disponible_hasta:
        fecha_alerta_compra = (
            fecha_disponible_hasta
            - timezone.timedelta(days=3)
        )

    materias_criticas = []

    for producto in productos_bajo_minimo_qs[:20]:
        materias_criticas.append({
            "producto": producto,
            "dias_restantes": 0,
        })

    contexto = {
        "titulo": "Dashboard Inventario",
        "total_productos": total_productos,
        "productos_bajo_minimo": productos_bajo_minimo_qs.count(),
        "valor_total": valor_total,
        "materias_criticas": materias_criticas,
        "fecha_disponible_hasta": fecha_disponible_hasta,
        "fecha_alerta_compra": fecha_alerta_compra,
        "dias_estimados_produccion": dias_estimados_produccion,
        "producto_limitante": producto_limitante,
    }

    return render(
        request,
        "inventario/dashboard.html",
        contexto
    )
# =====================================================
# PRÉSTAMOS DE MATERIA PRIMA
# =====================================================

@login_required
def crear_prestamo(request):
    empresa = obtener_empresa_usuario(request)

    productos = ProductoInventario.objects.filter(
        empresa=empresa,
        activo=True
    ).order_by("nombre")

    if request.method == "POST":
        producto = get_object_or_404(
            ProductoInventario,
            id=request.POST.get("producto_id"),
            empresa=empresa
        )

        tipo = request.POST.get("tipo")
        cantidad = convertir_decimal(request.POST.get("cantidad"), "0")

        prestamo = PrestamoMateriaPrima.objects.create(
            empresa=empresa,
            producto=producto,
            tipo=tipo,
            tercero=request.POST.get("tercero", "").strip(),
            cantidad=cantidad,
            fecha_prestamo=request.POST.get("fecha_prestamo") or timezone.localdate(),
            fecha_compromiso=request.POST.get("fecha_compromiso") or None,
            responsable_entrega=request.POST.get("responsable_entrega", "").strip(),
            responsable_recibe=request.POST.get("responsable_recibe", "").strip(),
            observacion=request.POST.get("observacion", "").strip(),
            usuario=request.user,
        )

        if tipo == "entregado":
            _movimiento_desde_vista(request,
                empresa=empresa,
                producto=producto,
                tipo="prestamo_entregado",
                cantidad=cantidad,
                referencia=f"PREST-{prestamo.id}",
                observacion=f"Préstamo entregado a {prestamo.tercero}",
                usuario=request.user,
            )

        if tipo == "recibido":
            _movimiento_desde_vista(request,
                empresa=empresa,
                producto=producto,
                tipo="prestamo_recibido",
                cantidad=cantidad,
                referencia=f"PREST-{prestamo.id}",
                observacion=f"Préstamo recibido de {prestamo.tercero}",
                usuario=request.user,
            )

        messages.success(request, "Préstamo registrado correctamente.")
        return redirect("inventario:prestamos")

    return render(request, "inventario/crear_prestamo.html", {
        "productos": productos,
    })


@login_required
def registrar_devolucion_prestamo(request, prestamo_id):
    empresa = obtener_empresa_usuario(request)

    prestamo = get_object_or_404(
        PrestamoMateriaPrima,
        id=prestamo_id,
        empresa=empresa
    )

    if request.method == "POST":
        cantidad = convertir_decimal(request.POST.get("cantidad_devuelta"), "0")

        if cantidad <= 0:
            messages.error(request, "La cantidad devuelta debe ser mayor que cero.")
            return redirect("inventario:prestamos")

        prestamo.cantidad_devuelta += cantidad
        prestamo.actualizar_estado()

        if prestamo.tipo == "entregado":
            tipo_movimiento = "devolucion_prestamo"
        else:
            tipo_movimiento = "salida"

        _movimiento_desde_vista(request,
            empresa=empresa,
            producto=prestamo.producto,
            tipo=tipo_movimiento,
            cantidad=cantidad,
            referencia=f"DEV-PREST-{prestamo.id}",
            observacion=f"Devolución de préstamo: {prestamo.tercero}",
            usuario=request.user,
        )

        messages.success(request, "Devolución registrada correctamente.")

    return redirect("inventario:prestamos")

@login_required
def producto_ficha(request, pk):
    from .models import RecetaProduccion, OrdenProduccion

    empresa = obtener_empresa_usuario(request)
    if not empresa:
        raise PermissionDenied
    producto = get_object_or_404(ProductoInventario, empresa=empresa, pk=pk)
    recetas = ordenes = None
    if empresa.modulo_inabie or request.user.has_perm("inventario.view_recetaproduccion"):
        recetas = RecetaProduccion.objects.filter(
            empresa=empresa, producto_terminado=producto,
        ).order_by("-version", "-pk")
    if request.user.has_perm("inventario.view_ordenproduccion"):
        ordenes = OrdenProduccion.objects.filter(
            empresa=empresa, producto_terminado=producto, receta__empresa=empresa,
        ).order_by("-fecha_programada", "-pk")[:8]
    return render(request, "inventario/producto_ficha.html", {
        "empresa": empresa, "producto": producto, "recetas": recetas, "ordenes": ordenes,
    })


@login_required
def productos_inventario(request):
    # El catálogo de solo lectura utiliza la empresa efectiva del shell en este render.
    return render(request, "inventario/productos.html", {"titulo": "Productos e inventario"})


def _valor_booleano(valor, defecto=True):
    if valor is None or valor == "":
        return defecto
    return str(valor).strip().lower() not in {
        "no", "false", "0", "inactivo", "falso", "n", "off"
    }


@login_required
def crear_producto_inventario(request):
    empresa = obtener_empresa_usuario(request)
    if not empresa:
        messages.error(request, "Tu usuario no tiene una empresa asociada.")
        return redirect("inicio")

    if request.method == "POST":
        codigo = request.POST.get("codigo", "").strip() or None
        nombre = request.POST.get("nombre", "").strip()
        tipo = request.POST.get("tipo") or "materia_prima"
        clasificacion = request.POST.get("clasificacion_operativa") or (
            "empaque" if tipo == "empaque"
            else "materia_prima" if tipo == "materia_prima"
            else "otro"
        )
        from .units import normalizar_unidad
        from .product_codes import siguiente_codigo_producto
        es_producto_terminado = tipo == "producto_terminado"
        unidad_medida = normalizar_unidad(
            request.POST.get("unidad_medida") if es_producto_terminado
            else request.POST.get("unidad_contenido_compra") or request.POST.get("unidad_medida") or "lb"
        )
        cantidad_por_empaque = Decimal("1") if es_producto_terminado else convertir_decimal(request.POST.get("contenido_compra") or request.POST.get("cantidad_por_empaque"), "1")
        stock_inicial = convertir_decimal(request.POST.get("stock_inicial"), "0")
        stock_minimo = convertir_decimal(request.POST.get("stock_minimo"), "0")
        precio = convertir_decimal(request.POST.get("precio_unitario_compra"), "0")

        errores = []
        if not nombre:
            errores.append("El nombre del producto es obligatorio.")
        if unidad_medida not in dict(ProductoInventario.UNIDADES_BASE):
            errores.append("Seleccione una unidad de contenido válida.")
        if codigo and ProductoInventario.objects.filter(empresa=empresa, codigo=codigo).exists():
            errores.append("Ya existe un producto con ese código.")
        if not es_producto_terminado and cantidad_por_empaque <= 0:
            errores.append("La cantidad por empaque debe ser mayor que cero.")
        if stock_inicial < 0:
            errores.append("El stock inicial no puede ser negativo.")
        if stock_minimo < 0:
            errores.append("El stock mínimo no puede ser negativo.")
        if precio < 0:
            errores.append("El precio de compra no puede ser negativo.")

        if errores:
            for error in errores:
                messages.error(request, error)
        else:
            with transaction.atomic():
                from conduces.models import Empresa
                Empresa.objects.select_for_update().get(pk=empresa.pk)
                if codigo and ProductoInventario.objects.filter(empresa=empresa, codigo=codigo).exists():
                    messages.error(request, "Ya existe un producto con ese código.")
                    return redirect("inventario:crear_producto_inventario")
                codigo = codigo or siguiente_codigo_producto(empresa=empresa, tipo=tipo)
                producto = ProductoInventario.objects.create(
                    empresa=empresa,
                    codigo=codigo,
                    nombre=nombre,
                    tipo=tipo,
                    clasificacion_operativa=clasificacion,
                    afecta_produccion=request.POST.get("afecta_produccion") == "on",
                    unidad_medida=unidad_medida,
                    unidad_contenido_compra="" if es_producto_terminado else unidad_medida,
                    unidad_compra="" if es_producto_terminado else request.POST.get("unidad_compra", "").strip(),
                    cantidad_por_empaque=cantidad_por_empaque,
                    stock_actual=Decimal("0"),
                    stock_minimo=Decimal("0") if es_producto_terminado else stock_minimo,
                    precio_unitario_compra=Decimal("0") if es_producto_terminado else precio,
                    porcentaje_itbis=Decimal("0") if es_producto_terminado else convertir_itbis(request.POST.get("porcentaje_itbis")),
                    proveedor="" if es_producto_terminado else request.POST.get("proveedor", "").strip(),
                    requiere_revision=False,
                    activo=request.POST.get("activo") == "on",
                )
                if stock_inicial > 0:
                    _movimiento_desde_vista(
                        request,
                        empresa=empresa,
                        producto=producto,
                        tipo="ajuste",
                        cantidad=stock_inicial,
                        referencia=f"INICIAL-{producto.codigo or producto.pk}",
                        observacion="Stock inicial registrado al crear el producto.",
                    )

            messages.success(request, "Producto creado correctamente.")
            return redirect("inventario:productos")

    return render(request, "inventario/crear_producto.html", {
        "titulo": "Nuevo producto",
        "tipos": ProductoInventario.TIPOS,
        "unidades": ProductoInventario.UNIDADES_BASE,
        "clasificaciones": ProductoInventario.CLASIFICACION_OPERATIVA,
    })


@login_required
def descargar_plantilla_inventario(request):
    empresa = obtener_empresa_usuario(request)
    vacia = request.GET.get("vacia") == "1"

    wb = Workbook()
    ws = wb.active
    ws.title = "Inventario"
    encabezados = [
        "codigo", "nombre", "tipo", "clasificacion_operativa",
        "afecta_produccion", "unidad_medida", "unidad_compra",
        "cantidad_por_empaque", "stock_actual", "stock_minimo",
        "precio_unitario_compra", "porcentaje_itbis", "proveedor", "activo",
        "origen_catalogo", "requiere_revision",
        "contenido_compra", "unidad_contenido", "precio_presentacion",
    ]
    ws.append(encabezados)

    if empresa and not vacia:
        for producto in ProductoInventario.objects.filter(empresa=empresa).order_by("tipo", "nombre"):
            ws.append([
                producto.codigo or "", producto.nombre, producto.tipo,
                producto.clasificacion_operativa, bool(producto.afecta_produccion),
                producto.unidad_medida, producto.unidad_compra or "",
                producto.cantidad_por_empaque, producto.stock_actual,
                producto.stock_minimo, producto.precio_unitario_compra,
                producto.porcentaje_itbis, producto.proveedor or "", bool(producto.activo),
                producto.origen_catalogo, bool(producto.requiere_revision),
                producto.cantidad_por_empaque, producto.unidad_contenido_compra or producto.unidad_medida,
                producto.precio_unitario_compra,
            ])

    nombre_archivo = "plantilla_inventario.xlsx" if vacia else "catalogo_inventario.xlsx"
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}"'
    wb.save(response)
    return response


@login_required
def cargar_inventario_excel(request):
    empresa = obtener_empresa_usuario(request)

    if request.method != "POST":
        return redirect("inventario:productos")

    archivo = request.FILES.get("archivo")
    if not archivo:
        messages.error(request, "Debe seleccionar un archivo Excel.")
        return redirect("inventario:productos")

    wb = load_workbook(archivo)
    ws = wb.active
    filas = list(ws.iter_rows(values_only=True))
    if not filas:
        messages.error(request, "El archivo está vacío.")
        return redirect("inventario:productos")

    encabezados = [str(valor or "").strip().lower() for valor in filas[0]]
    indice = {nombre: pos for pos, nombre in enumerate(encabezados)}
    faltantes = sorted({"nombre", "tipo"} - set(indice))
    if "unidad_medida" not in indice and "unidad_contenido" not in indice:
        faltantes.append("unidad_medida o unidad_contenido")
    if faltantes:
        messages.error(request, "Faltan columnas requeridas: " + ", ".join(faltantes))
        return redirect("inventario:productos")

    def valor(row, campo, defecto=None):
        pos = indice.get(campo)
        if pos is None or pos >= len(row):
            return defecto
        return row[pos]

    creados = 0
    actualizados = 0
    from .recipe_matching import normalizar_nombre
    from .recipe_catalog import evaluar_ingrediente
    from .units import normalizar_unidad, unidades_compatibles
    from .product_codes import siguiente_codigo_producto

    for row in filas[1:]:
        nombre = str(valor(row, "nombre", "") or "").strip()
        codigo = str(valor(row, "codigo", "") or "").strip() or None
        if not nombre:
            continue

        tipo = str(valor(row, "tipo", "materia_prima") or "materia_prima").strip().lower()
        unidad_contenido = normalizar_unidad(valor(row, "unidad_contenido") or valor(row, "unidad_medida") or "lb")
        unidad = normalizar_unidad(valor(row, "unidad_medida") or unidad_contenido)
        if unidad not in dict(ProductoInventario.UNIDADES_BASE) or not unidades_compatibles(unidad_contenido, unidad):
            messages.warning(request, f"{nombre}: unidad de compra incompatible o no reconocida; revise esta fila.")
            continue
        producto = None
        if codigo:
            producto = ProductoInventario.objects.filter(empresa=empresa, codigo=codigo).first()
        if producto is None:
            iguales = [p for p in ProductoInventario.objects.filter(empresa=empresa, tipo=tipo)
                       if normalizar_nombre(p.nombre) == normalizar_nombre(nombre)]
            if len(iguales) > 1:
                messages.warning(request, f"{nombre}: múltiples productos con nombre equivalente; revise esta fila.")
                continue
            if iguales:
                if not unidades_compatibles(iguales[0].unidad_medida, unidad):
                    messages.warning(request, f"{nombre}: unidad incompatible con el producto existente; revise esta fila.")
                    continue
                producto = iguales[0]
                if codigo and producto.codigo and producto.codigo != codigo and not (
                    producto.origen_catalogo == "RECETA" and producto.requiere_revision
                    and producto.codigo.startswith({"materia_prima": "MP-", "producto_terminado": "PT-"}.get(producto.tipo, "PRD-"))
                    and producto.codigo.rsplit("-", 1)[-1].isdigit()
                ):
                    messages.warning(request, f"{nombre}: el código no coincide con el producto existente; revise esta fila.")
                    continue
            elif tipo == "materia_prima" and evaluar_ingrediente(empresa=empresa, nombre=nombre, unidad=unidad).estado == "REVISAR":
                messages.warning(request, f"{nombre}: hay candidatos similares; revise esta fila antes de crear otro producto.")
                continue

        creado = producto is None
        if creado:
            producto = ProductoInventario(empresa=empresa, stock_actual=Decimal("0"), origen_catalogo="EXCEL")
            codigo = codigo or siguiente_codigo_producto(empresa=empresa, tipo=tipo)

        clasificacion = str(valor(row, "clasificacion_operativa", "") or "").strip().lower()
        if not clasificacion:
            clasificacion = "empaque" if tipo == "empaque" else "materia_prima" if tipo == "materia_prima" else "otro"

        producto.codigo = codigo or producto.codigo
        producto.nombre = nombre
        producto.tipo = tipo
        producto.clasificacion_operativa = clasificacion
        producto.afecta_produccion = _valor_booleano(valor(row, "afecta_produccion", True), True)
        producto.unidad_medida = producto.unidad_medida if not creado else unidad
        producto.unidad_contenido_compra = unidad_contenido
        producto.unidad_compra = str(valor(row, "unidad_compra", "") or "").strip()
        producto.cantidad_por_empaque = convertir_decimal(valor(row, "contenido_compra") or valor(row, "cantidad_por_empaque", 1), "1")
        producto.stock_minimo = convertir_decimal(valor(row, "stock_minimo", 0), "0")
        producto.precio_unitario_compra = convertir_decimal(valor(row, "precio_presentacion") if valor(row, "precio_presentacion") is not None else valor(row, "precio_unitario_compra", 0), "0")
        producto.porcentaje_itbis = convertir_itbis(valor(row, "porcentaje_itbis", 0))
        producto.proveedor = str(valor(row, "proveedor", "") or "").strip()
        producto.activo = _valor_booleano(valor(row, "activo", True), True)
        if producto.requiere_revision and producto.configuracion_compra_completa:
            producto.requiere_revision = False

        if producto.cantidad_por_empaque <= 0:
            messages.warning(request, f"{nombre}: cantidad por empaque inválida; se dejó en 1.")
            producto.cantidad_por_empaque = Decimal("1")

        producto.save()
        saldo_celda = valor(row, "stock_actual")
        saldo_objetivo = convertir_decimal(saldo_celda, "0") if saldo_celda is not None and saldo_celda != "" else None
        diferencia = saldo_objetivo - Decimal(producto.stock_actual or 0) if saldo_objetivo is not None else Decimal("0")
        if diferencia:
            _movimiento_desde_vista(
                request, empresa=empresa, producto=producto,
                tipo="ajuste" if diferencia > 0 else "salida",
                cantidad=abs(diferencia),
                referencia=f"IMPORT-{producto.codigo or producto.pk}-{saldo_objetivo}",
                observacion="Ajuste autorizado por importación de inventario.",
            )

        if creado:
            creados += 1
        else:
            actualizados += 1

    messages.success(request, f"Inventario cargado correctamente. Creados: {creados}. Actualizados: {actualizados}.")
    return redirect("inventario:productos")


@login_required
def recetas(request):
    empresa = obtener_empresa_usuario(request)

    recetas_qs = Receta.objects.filter(
        empresa=empresa
    ).select_related("producto") if empresa else Receta.objects.none()

    productos_produccion = ProductoProduccion.objects.filter(
        empresa=empresa,
        activo=True
    ).order_by("tipo", "nombre") if empresa else ProductoProduccion.objects.none()

    return render(request, "inventario/recetas.html", {
        "titulo": "Recetas de Producción",
        "recetas": recetas_qs,
        "productos_produccion": productos_produccion,
    })


@login_required
def prestamos(request):
    empresa = obtener_empresa_usuario(request)

    prestamos_qs = PrestamoMateriaPrima.objects.filter(
        empresa=empresa
    ).select_related("producto") if empresa else PrestamoMateriaPrima.objects.none()

    return render(request, "inventario/prestamos.html", {
        "titulo": "Préstamos de Materia Prima",
        "prestamos": prestamos_qs,
    })


@login_required
def ordenes_compra(request):
    empresa = obtener_empresa_usuario(request)

    ordenes = OrdenCompra.objects.filter(
        empresa=empresa
    ).order_by("-fecha", "-id") if empresa else OrdenCompra.objects.none()

    return render(request, "inventario/ordenes_compra.html", {
        "titulo": "Órdenes de Compra",
        "ordenes": ordenes,
    })


@login_required
def generar_orden_compra_sugerida(request):
    empresa = obtener_empresa_usuario(request)

    if request.method == "POST":
        orden = OrdenCompra.objects.create(
            empresa=empresa,
            proveedor=request.POST.get("proveedor"),
            ciudad=request.POST.get("ciudad"),
            fecha_inicio=request.POST.get("fecha_inicio"),
            fecha_fin=request.POST.get("fecha_fin"),
            fecha_requerida=request.POST.get("fecha_requerida") or None,
            observacion=request.POST.get("observacion"),
            creada_por=request.user,
            estado="borrador",
        )

        messages.success(
            request,
            f"Orden de compra {orden.numero} creada correctamente."
        )

        return redirect("inventario:detalle_orden_compra", orden.id)

    return render(request, "inventario/generar_orden_compra.html", {
        "titulo": "Generar orden de compra sugerida",
        "empresa": empresa,
    })


@login_required
def detalle_orden_compra(request, orden_id):
    empresa = obtener_empresa_usuario(request)

    orden = get_object_or_404(
        OrdenCompra,
        id=orden_id,
        empresa=empresa
    )

    return render(request, "inventario/detalle_orden_compra.html", {
        "orden": orden,
        "detalles": orden.detalles.all(),
    })


@login_required
def calcular_orden_compra(request, orden_id):
    empresa = obtener_empresa_usuario(request)

    orden = get_object_or_404(
        OrdenCompra,
        id=orden_id,
        empresa=empresa
    )

    if not orden.fecha_inicio or not orden.fecha_fin:
        messages.error(request, "La orden debe tener fecha inicio y fecha fin.")
        return redirect("inventario:detalle_orden_compra", orden.id)

    orden.detalles.all().delete()

    menus = MenuDiario.objects.filter(
        empresa=empresa,
        fecha__range=[orden.fecha_inicio, orden.fecha_fin]
    ).order_by("fecha")

    if not menus.exists():
        messages.error(request, "No hay menú diario registrado para el rango seleccionado.")
        return redirect("inventario:detalle_orden_compra", orden.id)

    centros = CentroEducativo.objects.filter(empresa=empresa)

    total_raciones = sum(
        Decimal(centro.matricula or 0)
        for centro in centros
    )

    if total_raciones <= 0:
        messages.error(request, "No hay matrícula registrada en los centros educativos.")
        return redirect("inventario:detalle_orden_compra", orden.id)

    necesidades = {}
    menus_sin_receta = []

    for menu in menus:
        producto_menu = (menu.producto or "").strip()
        receta = buscar_receta_por_producto(empresa, producto_menu)

        if not receta:
            menus_sin_receta.append(producto_menu)
            continue

        for detalle in receta.detalles.all():
            materia = detalle.materia_prima

            if not receta.rendimiento_unidades:
                continue

            cantidad_por_racion = Decimal(detalle.cantidad or 0) / Decimal(receta.rendimiento_unidades)
            cantidad_necesaria_dia = cantidad_por_racion * total_raciones

            porcentaje_variacion = Decimal(receta.porcentaje_variacion or 0)

            if porcentaje_variacion > 0:
                cantidad_necesaria_dia = cantidad_necesaria_dia * (
                    Decimal("1") + (porcentaje_variacion / Decimal("100"))
                )

            if materia.id not in necesidades:
                necesidades[materia.id] = {
                    "producto": materia,
                    "cantidad_necesaria": Decimal("0"),
                }

            necesidades[materia.id]["cantidad_necesaria"] += cantidad_necesaria_dia

    for item in necesidades.values():
        producto = item["producto"]
        cantidad_necesaria = item["cantidad_necesaria"]
        cantidad_disponible = Decimal(producto.stock_actual or 0)

        cantidad_faltante = cantidad_necesaria - cantidad_disponible

        if cantidad_faltante < 0:
            cantidad_faltante = Decimal("0")

        cantidad_sugerida = cantidad_empaques_sugeridos(
            cantidad_faltante,
            producto.cantidad_por_empaque
        )

        if cantidad_sugerida <= 0:
            continue

        DetalleOrdenCompra.objects.create(
            orden=orden,
            producto=producto,
            unidad_base=producto.unidad_medida,
            unidad_compra=producto.unidad_compra,
            cantidad_necesaria=cantidad_necesaria,
            cantidad_disponible=cantidad_disponible,
            cantidad_faltante=cantidad_faltante,
            cantidad_sugerida_compra=cantidad_sugerida,
            cantidad_compra=cantidad_sugerida,
            precio_unitario_compra=producto.precio_unitario_compra,
            porcentaje_itbis=producto.porcentaje_itbis,
        )

    orden.recalcular_totales()

    if menus_sin_receta:
        messages.warning(
            request,
            "La orden fue calculada, pero algunos productos del menú no tenían receta registrada: "
            + ", ".join(sorted(set(menus_sin_receta)))
        )
    else:
        messages.success(
            request,
            "Orden de compra calculada correctamente según recetas, menú e inventario disponible."
        )

    return redirect("inventario:detalle_orden_compra", orden.id)


# =====================================================
# PDF ORDEN DE COMPRA
# =====================================================

@login_required
def generar_pdf_orden_compra_response(request, orden_id, descargar=False):
    empresa = obtener_empresa_usuario(request)

    orden = get_object_or_404(
        OrdenCompra,
        id=orden_id,
        empresa=empresa
    )

    detalles = orden.detalles.all()

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)

    width, height = letter
    margen_x = 55
    y = 745

    meses = {
        1: "enero", 2: "febrero", 3: "marzo", 4: "abril",
        5: "mayo", 6: "junio", 7: "julio", 8: "agosto",
        9: "septiembre", 10: "octubre", 11: "noviembre", 12: "diciembre",
    }

    def fecha_larga(fecha):
        if not fecha:
            return "-"
        return f"{fecha.day} de {meses[fecha.month]} de {fecha.year}"

    def pie_pagina():
        pdf.setFont("Helvetica", 7)
        pdf.drawCentredString(width / 2, 25, f"Página {pdf.getPageNumber()}")

    def encabezado():
        y_local = 745

        if empresa and empresa.logo:
            try:
                with empresa.logo.storage.open(
                    empresa.logo.name,
                    "rb",
                ) as archivo_logo:
                    logo = ImageReader(
                        __import__("io").BytesIO(
                            archivo_logo.read()
                        )
                    )
                pdf.drawImage(
                    logo,
                    width / 2 - 45,
                    704,
                    width=90,
                    height=52,
                    preserveAspectRatio=True,
                    mask="auto"
                )
                y_local = 698
            except Exception:
                pass

        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawCentredString(width / 2, y_local, (empresa.nombre or "").upper())

        y_local -= 12
        pdf.setFont("Helvetica", 7)
        pdf.drawCentredString(width / 2, y_local, empresa.direccion or "")

        y_local -= 10
        pdf.drawCentredString(width / 2, y_local, f"Teléfono: {empresa.telefono or ''}")

        y_local -= 10
        pdf.drawCentredString(width / 2, y_local, f"RNC: {empresa.rnc or ''}")

        return y_local - 35

    def nueva_pagina():
        pie_pagina()
        pdf.showPage()
        return encabezado()

    y = encabezado()

    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawCentredString(width / 2, y, "ORDEN DE COMPRA")

    y -= 25

    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(margen_x, y, f"No. Orden: {orden.numero}")

    pdf.drawRightString(
    width - margen_x,
    y,
    orden.ciudad or empresa.ciudad or "Santo Domingo Este"
)

    y -= 11

    pdf.setFont("Helvetica", 8)
    pdf.drawRightString(
    width - margen_x,
    y,
    fecha_larga(orden.fecha)
)

    y -= 18

    pdf.drawString(
    margen_x,
    y,
    f"Fecha requerida: {fecha_larga(orden.fecha_requerida)}"
)

    y -= 16

    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(margen_x, y, "Proveedor:")

    pdf.setFont("Helvetica", 8)
    pdf.drawString(
    margen_x + 65,
    y,
    orden.proveedor or "-"
)

    y -= 16

    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(margen_x, y, "Período cubierto:")

    pdf.setFont("Helvetica", 8)
    pdf.drawString(
    margen_x + 92,
    y,
    f"{fecha_larga(orden.fecha_inicio)} al {fecha_larga(orden.fecha_fin)}"
)

    y -= 25

    estilo_producto = ParagraphStyle(
        name="ProductoOC",
        fontName="Helvetica",
        fontSize=7,
        leading=8,
    )

    data = [[
        "No.",
        "Producto",
        "Unidad de compra",
        "Cantidad solicitada",
        "Observación",
    ]]

    for index, detalle in enumerate(detalles, start=1):
        data.append([
            str(index),
            Paragraph(detalle.nombre_producto(), estilo_producto),
            detalle.unidad_compra or "-",
            f"{detalle.cantidad_compra:,.2f}",
            Paragraph(detalle.observacion or "", estilo_producto),
        ])

    if not detalles.exists():
        data.append([
            "-",
            "No hay productos registrados en esta orden.",
            "-",
            "-",
            "-",
        ])

    col_widths = [30, 220, 110, 100, 95]

    def crear_tabla(tabla_data):
        tabla = Table(tabla_data, colWidths=col_widths, repeatRows=1)
        tabla.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.35, colors.black),
            ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, 0), 6.5),
            ("ALIGN", (0, 0), (-1, 0), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 1), (-1, -1), 7),
            ("ALIGN", (0, 1), (0, -1), "CENTER"),
            ("ALIGN", (2, 1), (3, -1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return tabla

    encabezado_tabla = data[0]
    filas_tabla = data[1:]
    indice = 0

    while indice < len(filas_tabla):
        espacio_disponible = y - 95

        if espacio_disponible < 100:
            y = nueva_pagina()
            espacio_disponible = y - 95

        tabla = None
        alto_tabla = 0
        filas_que_caben = 0
        max_filas = len(filas_tabla) - indice

        for cantidad_filas in range(max_filas, 0, -1):
            bloque = filas_tabla[indice:indice + cantidad_filas]
            tabla_prueba = crear_tabla([encabezado_tabla] + bloque)
            _, alto_prueba = tabla_prueba.wrap(0, 0)

            if alto_prueba <= espacio_disponible:
                tabla = tabla_prueba
                alto_tabla = alto_prueba
                filas_que_caben = cantidad_filas
                break

        if tabla is None:
            y = nueva_pagina()
            continue

        tabla.drawOn(pdf, margen_x, y - alto_tabla)
        y = y - alto_tabla - 20
        indice += filas_que_caben

    if orden.observacion:
        if y < 150:
            y = nueva_pagina()

        pdf.setFont("Helvetica-Bold", 8)
        pdf.drawString(margen_x, y, "Observación general:")

        y -= 13

        estilo_obs = ParagraphStyle(
            name="ObsOC",
            fontName="Helvetica",
            fontSize=8,
            leading=11,
        )

        parrafo_obs = Paragraph(orden.observacion, estilo_obs)
        _, alto_obs = parrafo_obs.wrap(width - (margen_x * 2), 70)
        parrafo_obs.drawOn(pdf, margen_x, y - alto_obs)

        y = y - alto_obs - 25

    if y < 150:
        y = nueva_pagina()

    pdf.setFont("Helvetica", 8)
    pdf.drawString(margen_x, y, "Atentamente,")

    y -= 55

    pdf.line(margen_x, y, margen_x + 210, y)
    pdf.line(width - margen_x - 210, y, width - margen_x, y)

    y -= 12

    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(margen_x, y, "SOLICITADO POR")
    pdf.drawString(width - margen_x - 210, y, "RECIBIDO / PROVEEDOR")

    pie_pagina()

    pdf.save()
    buffer.seek(0)

    response = HttpResponse(buffer, content_type="application/pdf")

    if descargar:
        response["Content-Disposition"] = f'attachment; filename="orden_compra_{orden.numero}.pdf"'
    else:
        response["Content-Disposition"] = f'inline; filename="orden_compra_{orden.numero}.pdf"'

    return response


@login_required
def pdf_orden_compra(request, orden_id):
    return generar_pdf_orden_compra_response(
        request,
        orden_id,
        descargar=False
    )


@login_required
def descargar_pdf_orden_compra(request, orden_id):
    return generar_pdf_orden_compra_response(
        request,
        orden_id,
        descargar=True
    )

@login_required
def actualizar_detalle_orden(request, detalle_id):
    empresa = obtener_empresa_usuario(request)

    detalle = get_object_or_404(
        DetalleOrdenCompra,
        id=detalle_id,
        orden__empresa=empresa
    )

    if request.method == "POST":

        detalle.cantidad_compra = convertir_decimal(
            request.POST.get("cantidad_compra"),
            "0"
        )

        detalle.precio_unitario_compra = convertir_decimal(
            request.POST.get("precio_unitario_compra"),
            "0"
        )

        detalle.observacion = request.POST.get("observacion", "").strip()

        detalle.save()

        detalle.orden.recalcular_totales()

        messages.success(
            request,
            "Producto actualizado correctamente."
        )

    return redirect(
        "inventario:detalle_orden_compra",
        detalle.orden.id
    )


@login_required
def eliminar_detalle_orden(request, detalle_id):
    empresa = obtener_empresa_usuario(request)

    detalle = get_object_or_404(
        DetalleOrdenCompra,
        id=detalle_id,
        orden__empresa=empresa
    )

    orden = detalle.orden

    detalle.delete()

    orden.recalcular_totales()

    messages.success(
        request,
        "Producto eliminado correctamente."
    )

    return redirect(
        "inventario:detalle_orden_compra",
        orden.id
    )
@login_required
def agregar_producto_manual_orden(request, orden_id):
    empresa = obtener_empresa_usuario(request)

    orden = get_object_or_404(
        OrdenCompra,
        id=orden_id,
        empresa=empresa
    )

    if request.method == "POST":
        DetalleOrdenCompra.objects.create(
            orden=orden,
            producto_manual=request.POST.get("producto_manual", "").strip(),
            unidad_compra=request.POST.get("unidad_compra", "").strip(),
            cantidad_necesaria=convertir_decimal(request.POST.get("cantidad_compra"), "0"),
            cantidad_disponible=Decimal("0"),
            cantidad_faltante=convertir_decimal(request.POST.get("cantidad_compra"), "0"),
            cantidad_sugerida_compra=convertir_decimal(request.POST.get("cantidad_compra"), "0"),
            cantidad_compra=convertir_decimal(request.POST.get("cantidad_compra"), "0"),
            precio_unitario_compra=convertir_decimal(request.POST.get("precio_unitario_compra"), "0"),
            porcentaje_itbis=Decimal("0"),
            observacion=request.POST.get("observacion", "").strip(),
        )

        orden.recalcular_totales()

        messages.success(request, "Producto manual agregado correctamente.")

    return redirect("inventario:detalle_orden_compra", orden.id)
# =====================================================
# RECIBIR ORDEN DE COMPRA
# =====================================================

@login_required
def recibir_orden_compra(request, orden_id):
    empresa = obtener_empresa_usuario(request)

    orden = get_object_or_404(
        OrdenCompra,
        id=orden_id,
        empresa=empresa
    )

    if orden.inventario_actualizado:
        messages.warning(
            request,
            "Esta orden ya fue recibida anteriormente."
        )

        return redirect(
            "inventario:detalle_orden_compra",
            orden.id
        )

    detalles = orden.detalles.all()

    if not detalles.exists():
        messages.error(
            request,
            "La orden no tiene productos."
        )

        return redirect(
            "inventario:detalle_orden_compra",
            orden.id
        )

    for detalle in detalles:

        # Solo productos reales de inventario
        if not detalle.producto:
            continue

        producto = detalle.producto

        cantidad_empaques = Decimal(detalle.cantidad_compra or 0)

        cantidad_por_empaque = Decimal(
            producto.cantidad_por_empaque or 1
        )

        cantidad_total_base = (
            cantidad_empaques * cantidad_por_empaque
        )

        _movimiento_desde_vista(request,
            empresa=empresa,
            producto=producto,
            tipo="entrada_compra",
            cantidad=cantidad_total_base,
            costo_unitario=detalle.precio_unitario_compra or 0,
            fecha=timezone.localdate(),
            referencia=orden.numero,
            observacion=f"Entrada automática por orden de compra {orden.numero}",
            usuario=request.user,
        )

    orden.estado = "recibida"
    orden.fecha_recepcion = timezone.localdate()
    orden.recibida_por = request.user
    orden.inventario_actualizado = True

    orden.save(
        update_fields=[
            "estado",
            "fecha_recepcion",
            "recibida_por",
            "inventario_actualizado",
        ]
    )

    messages.success(
        request,
        f"Orden {orden.numero} recibida e inventario actualizado correctamente."
    )

    return redirect(
        "inventario:detalle_orden_compra",
        orden.id
    )
# =====================================================
# PRODUCCIÓN AUTOMÁTICA
# =====================================================

@login_required
def produccion(request):
    empresa = obtener_empresa_usuario(request)

    producciones = ProduccionProgramada.objects.filter(
        empresa=empresa
    ).select_related(
        "producto",
        "receta",
        "usuario"
    ).order_by("-fecha", "-id") if empresa else ProduccionProgramada.objects.none()

    return render(request, "inventario/produccion.html", {
        "producciones": producciones,
    })


@login_required
def generar_produccion_desde_menu(request):
    empresa = obtener_empresa_usuario(request)

    if request.method == "POST":
        fecha_inicio = request.POST.get("fecha_inicio")
        fecha_fin = request.POST.get("fecha_fin")

        if not fecha_inicio or not fecha_fin:
            messages.error(request, "Debe seleccionar fecha inicio y fecha fin.")
            return redirect("inventario:produccion")

        menus = MenuDiario.objects.filter(
            empresa=empresa,
            fecha__range=[fecha_inicio, fecha_fin]
        ).order_by("fecha")

        if not menus.exists():
            messages.error(request, "No hay menú diario registrado para ese rango.")
            return redirect("inventario:produccion")

        centros = CentroEducativo.objects.filter(empresa=empresa)

        total_raciones = sum(
            Decimal(centro.matricula or 0)
            for centro in centros
        )

        if total_raciones <= 0:
            messages.error(request, "No hay matrícula registrada en los centros educativos.")
            return redirect("inventario:produccion")

        creadas = 0
        sin_receta = []

        for menu in menus:
            producto_menu = (menu.producto or "").strip()
            receta = buscar_receta_por_producto(empresa, producto_menu)

            if not receta:
                sin_receta.append(producto_menu)
                continue

            ProduccionProgramada.objects.get_or_create(
                empresa=empresa,
                fecha=menu.fecha,
                producto=receta.producto,
                receta=receta,
                defaults={
                    "cantidad_unidades": total_raciones,
                    "estado": "programada",
                    "usuario": request.user,
                    "observacion": f"Producción generada automáticamente desde menú: {producto_menu}",
                }
            )

            creadas += 1

        if creadas:
            messages.success(request, f"Producciones generadas correctamente: {creadas}.")

        if sin_receta:
            messages.warning(
                request,
                "Algunos productos del menú no tienen receta registrada: "
                + ", ".join(sorted(set(sin_receta)))
            )

        return redirect("inventario:produccion")

    return redirect("inventario:produccion")


@login_required
def detalle_produccion(request, produccion_id):
    empresa = obtener_empresa_usuario(request)

    produccion = get_object_or_404(
        ProduccionProgramada,
        id=produccion_id,
        empresa=empresa
    )

    detalles = []

    for detalle in produccion.receta.detalles.all():
        cantidad_por_unidad = Decimal(detalle.cantidad or 0) / Decimal(produccion.receta.rendimiento_unidades or 1)
        cantidad_necesaria = cantidad_por_unidad * Decimal(produccion.cantidad_unidades or 0)

        porcentaje_variacion = Decimal(produccion.receta.porcentaje_variacion or 0)

        if porcentaje_variacion > 0:
            cantidad_necesaria = cantidad_necesaria * (
                Decimal("1") + (porcentaje_variacion / Decimal("100"))
            )

        detalles.append({
            "producto": detalle.materia_prima,
            "cantidad_necesaria": cantidad_necesaria,
            "stock_actual": detalle.materia_prima.stock_actual,
            "unidad": detalle.materia_prima.get_unidad_medida_display(),
            "costo_estimado": cantidad_necesaria * detalle.materia_prima.costo_unitario,
        })

    costo_estimado = sum(item["costo_estimado"] for item in detalles)

    return render(request, "inventario/detalle_produccion.html", {
        "produccion": produccion,
        "detalles": detalles,
        "costo_estimado": costo_estimado,
    })


@login_required
def ejecutar_produccion(request, produccion_id):
    empresa = obtener_empresa_usuario(request)

    produccion = get_object_or_404(
        ProduccionProgramada,
        id=produccion_id,
        empresa=empresa
    )

    if produccion.estado == "ejecutada":
        messages.warning(request, "Esta producción ya fue ejecutada anteriormente.")
        return redirect("inventario:detalle_produccion", produccion.id)

    if not produccion.receta or not produccion.receta.detalles.exists():
        messages.error(request, "Esta producción no tiene receta o ingredientes registrados.")
        return redirect("inventario:detalle_produccion", produccion.id)

    costo_real = Decimal("0")

    for detalle in produccion.receta.detalles.all():
        materia = detalle.materia_prima

        cantidad_por_unidad = Decimal(detalle.cantidad or 0) / Decimal(produccion.receta.rendimiento_unidades or 1)
        cantidad_consumir = cantidad_por_unidad * Decimal(produccion.cantidad_unidades or 0)

        porcentaje_variacion = Decimal(produccion.receta.porcentaje_variacion or 0)

        if porcentaje_variacion > 0:
            cantidad_consumir = cantidad_consumir * (
                Decimal("1") + (porcentaje_variacion / Decimal("100"))
            )

        costo_real += cantidad_consumir * materia.costo_unitario

        _movimiento_desde_vista(request,
            empresa=empresa,
            producto=materia,
            tipo="produccion",
            cantidad=cantidad_consumir,
            costo_unitario=materia.costo_unitario,
            fecha=produccion.fecha,
            referencia=f"PROD-{produccion.id}",
            observacion=f"Consumo automático por producción de {produccion.producto.nombre}",
            usuario=request.user,
        )

    produccion.estado = "ejecutada"
    produccion.ejecutada_en = timezone.now()
    produccion.usuario = request.user

    # Si agregaste estos campos al modelo, se guardarán; si no, omite estas dos líneas.
    if hasattr(produccion, "costo_real"):
        produccion.costo_real = costo_real

    produccion.save()

    messages.success(
        request,
        f"Producción ejecutada correctamente. Costo estimado: RD$ {costo_real:,.2f}"
    )

    return redirect("inventario:detalle_produccion", produccion.id)
@login_required
def generar_proyeccion_consumo(request):

    empresa = obtener_empresa_usuario(request)

    fecha_inicio = request.POST.get("fecha_inicio")
    fecha_fin = request.POST.get("fecha_fin")

    menus = MenuDiario.objects.filter(
        empresa=empresa,
        fecha__range=[fecha_inicio, fecha_fin]
    )

    centros = CentroEducativo.objects.filter(
        empresa=empresa
    )

    total_raciones = sum(
        Decimal(c.matricula or 0)
        for c in centros
    )

    ProyeccionConsumoDiario.objects.filter(
        empresa=empresa,
        fecha__range=[fecha_inicio, fecha_fin]
    ).delete()

    for menu in menus:

        receta = buscar_receta_por_producto(
            empresa,
            menu.producto
        )

        if not receta:
            continue

        for detalle in receta.detalles.all():

            cantidad_por_racion = (
                Decimal(detalle.cantidad)
                / Decimal(receta.rendimiento_unidades)
            )

            cantidad_total = (
                cantidad_por_racion
                * total_raciones
            )

            if receta.porcentaje_variacion:
                cantidad_total *= (
                    Decimal("1")
                    + (
                        Decimal(receta.porcentaje_variacion)
                        / Decimal("100")
                    )
                )

            ProyeccionConsumoDiario.objects.create(
                empresa=empresa,
                fecha=menu.fecha,
                producto_menu=menu.producto,
                receta=receta,
                materia_prima=detalle.materia_prima,
                raciones=total_raciones,
                cantidad_proyectada=cantidad_total,
                generado_por=request.user
            )

    messages.success(
        request,
        "Proyección automática generada correctamente."
    )

    return redirect("inventario:dashboard")

@login_required
def registrar_consumo_manual(request, produccion_id):

    empresa = obtener_empresa_usuario(request)

    produccion = get_object_or_404(
        ProduccionProgramada,
        id=produccion_id,
        empresa=empresa
    )

    if request.method == "POST":

        producto_id = request.POST.get("producto")
        cantidad = convertir_decimal(request.POST.get("cantidad"))

        observacion = request.POST.get("observacion")

        producto = get_object_or_404(
            ProductoInventario,
            id=producto_id,
            empresa=empresa
        )
        from .units import convertir
        from django.core.exceptions import ValidationError
        from decimal import ROUND_HALF_UP
        try:
            cantidad = (convertir(cantidad, request.POST.get("unidad_cantidad") or producto.unidad_medida, producto.unidad_medida)
                + convertir(convertir_decimal(request.POST.get("cantidad_adicional"), "0"), request.POST.get("unidad_adicional") or producto.unidad_medida, producto.unidad_medida)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            if cantidad <= 0:
                raise ValidationError("La cantidad debe ser positiva.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("inventario:detalle_produccion", produccion.id)

        with transaction.atomic():
            DetalleConsumoProduccion.objects.create(
                produccion=produccion,
                producto=producto,
                cantidad=cantidad,
                observacion=observacion,
                usuario=request.user
            )

            _movimiento_desde_vista(request,
                empresa=empresa,
                producto=producto,
                tipo="salida",
                cantidad=cantidad,
                observacion=f"Consumo manual producción #{produccion.id}",
                usuario=request.user
            )

        messages.success(
            request,
            "Consumo manual registrado."
        )

    return redirect(
        "inventario:detalle_produccion",
        produccion.id
    )
@login_required
def pdf_inventario(request):

    empresa = obtener_empresa_usuario(request)

    productos = ProductoInventario.objects.filter(
        empresa=empresa,
        activo=True
    ).order_by("nombre")

    response = HttpResponse(
        content_type="application/pdf"
    )

    response["Content-Disposition"] = (
        'inline; filename="inventario.pdf"'
    )

    pdf = canvas.Canvas(response, pagesize=letter)

    width, height = letter

    y = height - 50

    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(40, y, "Inventario disponible")

    y -= 30

    data = [[
        "Producto",
        "Tipo",
        "Unidad",
        "Disponible",
        "Mínimo",
        "Estado"
    ]]

    for producto in productos:

        estado = "OK"

        if producto.esta_bajo_minimo():
            estado = "CRÍTICO"

        data.append([
            producto.nombre,
            producto.get_tipo_display(),
            producto.get_unidad_medida_display(),
            f"{producto.stock_actual}",
            f"{producto.stock_minimo}",
            estado,
        ])

    tabla = Table(data, colWidths=[
        180,
        90,
        70,
        70,
        70,
        70,
    ])

    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
    ]))

    tabla.wrapOn(pdf, width, height)
    tabla.drawOn(pdf, 40, y - (len(data) * 18))

    pdf.save()

    return response

# =====================================================
# CRUD RECETAS
# =====================================================

@login_required
def crear_producto_produccion(request):
    empresa = obtener_empresa_usuario(request)

    if request.method == "POST":
        ProductoProduccion.objects.create(
            empresa=empresa,
            nombre=request.POST.get("nombre", "").strip(),
            tipo=request.POST.get("tipo"),
            unidad_resultado="unidad",
            activo=True,
        )

        messages.success(request, "Producto de producción creado correctamente.")

    return redirect("inventario:recetas")


@login_required
def crear_receta(request):
    empresa = obtener_empresa_usuario(request)

    if request.method == "POST":
        producto = get_object_or_404(
            ProductoProduccion,
            id=request.POST.get("producto_id"),
            empresa=empresa
        )

        Receta.objects.create(
            empresa=empresa,
            producto=producto,
            nombre=request.POST.get("nombre", "").strip(),
            rendimiento_unidades=convertir_decimal(request.POST.get("rendimiento_unidades"), "1"),
            porcentaje_variacion=convertir_decimal(request.POST.get("porcentaje_variacion"), "0"),
            observaciones=request.POST.get("observaciones", "").strip(),
            activa=True,
        )

        messages.success(request, "Receta creada correctamente.")

    return redirect("inventario:recetas")


@login_required
def detalle_receta(request, receta_id):
    empresa = obtener_empresa_usuario(request)

    receta = get_object_or_404(
        Receta,
        id=receta_id,
        empresa=empresa
    )

    productos_inventario = ProductoInventario.objects.filter(
        empresa=empresa,
        activo=True
    ).order_by("tipo", "nombre")

    detalles = receta.detalles.select_related("materia_prima")

    costo_total = Decimal("0")

    for detalle in detalles:
        costo_total += Decimal(detalle.cantidad or 0) * Decimal(detalle.materia_prima.costo_unitario or 0)

    costo_por_unidad = Decimal("0")

    if receta.rendimiento_unidades:
        costo_por_unidad = costo_total / Decimal(receta.rendimiento_unidades)

    return render(request, "inventario/detalle_receta.html", {
        "receta": receta,
        "detalles": detalles,
        "productos_inventario": productos_inventario,
        "costo_total": costo_total,
        "costo_por_unidad": costo_por_unidad,
    })


@login_required
def agregar_ingrediente_receta(request, receta_id):
    empresa = obtener_empresa_usuario(request)

    receta = get_object_or_404(
        Receta,
        id=receta_id,
        empresa=empresa
    )

    if request.method == "POST":
        materia_prima = get_object_or_404(
            ProductoInventario,
            id=request.POST.get("materia_prima_id"),
            empresa=empresa
        )

        DetalleReceta.objects.update_or_create(
            receta=receta,
            materia_prima=materia_prima,
            defaults={
                "cantidad": convertir_decimal(request.POST.get("cantidad"), "0"),
                "unidad_medida": request.POST.get("unidad_medida") or materia_prima.unidad_medida,
                "porcentaje": convertir_decimal(request.POST.get("porcentaje"), "0"),
            }
        )

        messages.success(request, "Ingrediente agregado correctamente.")

    return redirect("inventario:detalle_receta", receta.id)


@login_required
def eliminar_ingrediente_receta(request, detalle_id):
    empresa = obtener_empresa_usuario(request)

    detalle = get_object_or_404(
        DetalleReceta,
        id=detalle_id,
        receta__empresa=empresa
    )

    receta_id = detalle.receta.id
    detalle.delete()

    messages.success(request, "Ingrediente eliminado correctamente.")

    return redirect("inventario:detalle_receta", receta_id)
# =====================================================
# MOVIMIENTOS
# =====================================================

@login_required
def movimientos(request):
    empresa = obtener_empresa_usuario(request)
    if not empresa:
        raise PermissionDenied
    movimientos_qs = MovimientoInventario.objects.filter(
        empresa=empresa, producto__empresa=empresa,
    ).select_related("producto", "usuario").order_by("-fecha", "-id")
    q = request.GET.get("q", "").strip()
    if q:
        movimientos_qs = movimientos_qs.filter(
            models.Q(referencia__icontains=q) | models.Q(producto__nombre__icontains=q)
            | models.Q(producto__codigo__icontains=q)
        )
    articulo = None
    if request.GET.get("producto"):
        raw = request.GET["producto"]
        articulo = get_object_or_404(ProductoInventario, empresa=empresa,
                                     pk=int(raw) if raw.isdecimal() and len(raw) < 19 else 0)
        movimientos_qs = movimientos_qs.filter(producto=articulo)
    tipo = request.GET.get("tipo", "")
    if tipo:
        movimientos_qs = movimientos_qs.filter(tipo=tipo)
    contexto = {
        "empresa": empresa, "titulo": "Movimientos de inventario",
        "articulo": articulo, "movimientos": Paginator(movimientos_qs, 40).get_page(request.GET.get("page")),
        "q": q, "tipo": tipo, "tipos": MovimientoInventario.TIPOS,
    }

    return render(
        request,
        "inventario/movimientos.html",
        contexto
    )
# =====================================================
# EDICIÓN DE INVENTARIO / KARDEX / MOVIMIENTOS MANUALES
# =====================================================

@login_required
def editar_producto_inventario(request, producto_id):
    empresa = obtener_empresa_usuario(request)

    producto = get_object_or_404(
        ProductoInventario,
        id=producto_id,
        empresa=empresa
    )

    if request.method == "POST":
        from .units import normalizar_unidad, unidades_compatibles
        from .product_codes import siguiente_codigo_producto
        codigo_nuevo = request.POST.get("codigo", "").strip() or None
        if producto.es_producto_terminado:
            nombre_nuevo = request.POST.get("nombre", "").strip()
            unidad_nueva = normalizar_unidad(request.POST.get("unidad_medida") or producto.unidad_medida)
            if codigo_nuevo and ProductoInventario.objects.filter(
                empresa=empresa, codigo=codigo_nuevo).exclude(pk=producto.pk).exists():
                messages.error(request, "Ya existe otro producto con ese código en la empresa.")
                return redirect("inventario:editar_producto_inventario", producto_id=producto.pk)
            if not nombre_nuevo or unidad_nueva not in dict(ProductoInventario.UNIDADES_BASE):
                messages.error(request, "Revise el nombre y la unidad de producción.")
                return redirect("inventario:editar_producto_inventario", producto_id=producto.pk)
            producto.codigo = codigo_nuevo or siguiente_codigo_producto(empresa=empresa, tipo=producto.tipo)
            producto.nombre = nombre_nuevo
            producto.unidad_medida = unidad_nueva
            producto.activo = request.POST.get("activo") == "on"
            producto.save(update_fields=["codigo", "nombre", "unidad_medida", "activo", "actualizado_en"])
            messages.success(request, "Producto actualizado correctamente.")
            return redirect("inventario:productos")
        unidad_contenido = normalizar_unidad(request.POST.get("unidad_contenido_compra") or request.POST.get("unidad_medida") or producto.unidad_medida)
        unidad_nueva = producto.unidad_medida if "unidad_contenido_compra" in request.POST else request.POST.get("unidad_medida")
        tipo_nuevo = request.POST.get("tipo")
        if codigo_nuevo and ProductoInventario.objects.filter(
            empresa=empresa, codigo=codigo_nuevo).exclude(pk=producto.pk).exists():
            messages.error(request, "Ya existe otro producto con ese código en la empresa.")
            return redirect("inventario:editar_producto_inventario", producto_id=producto.pk)
        if producto.uso_en_recetas_produccion.exists() and (
            unidad_nueva != producto.unidad_medida or tipo_nuevo != producto.tipo
        ):
            messages.error(request, "No cambie tipo ni unidad base de un ingrediente usado en recetas; requiere revisión de las fórmulas.")
            return redirect("inventario:editar_producto_inventario", producto_id=producto.pk)
        if unidad_contenido not in dict(ProductoInventario.UNIDADES_BASE) or not unidades_compatibles(unidad_contenido, unidad_nueva):
            messages.error(request, "La presentación requiere una unidad compatible con la unidad interna; no se convierten masa y volumen.")
            return redirect("inventario:editar_producto_inventario", producto_id=producto.pk)
        producto.codigo = codigo_nuevo or siguiente_codigo_producto(empresa=empresa, tipo=tipo_nuevo)
        producto.nombre = request.POST.get("nombre", "").strip()
        producto.tipo = request.POST.get("tipo")
        producto.unidad_medida = request.POST.get("unidad_medida")
        producto.unidad_medida = unidad_nueva
        producto.unidad_contenido_compra = unidad_contenido
        producto.unidad_compra = request.POST.get("unidad_compra", "").strip()
        producto.cantidad_por_empaque = convertir_decimal(request.POST.get("contenido_compra") or request.POST.get("cantidad_por_empaque"), "1")
        producto.stock_minimo = convertir_decimal(request.POST.get("stock_minimo"), "0")
        producto.precio_unitario_compra = convertir_decimal(request.POST.get("precio_unitario_compra"), "0")
        producto.porcentaje_itbis = convertir_itbis(request.POST.get("porcentaje_itbis"))
        producto.proveedor = request.POST.get("proveedor", "").strip()
        producto.activo = request.POST.get("activo") == "on"
        producto.clasificacion_operativa = request.POST.get(
    "clasificacion_operativa"
)

        producto.afecta_produccion = (
    request.POST.get("afecta_produccion") == "on"
)
        if not producto.nombre or producto.cantidad_por_empaque <= 0 or producto.stock_minimo < 0 or producto.precio_unitario_compra < 0:
            messages.error(request, "Revise nombre, empaque, stock mínimo y precio del producto.")
            return redirect("inventario:editar_producto_inventario", producto_id=producto.pk)
        if producto.requiere_revision and producto.configuracion_compra_completa:
            producto.requiere_revision = False
        producto.save()

        messages.success(request, "Producto actualizado correctamente.")
        return redirect("inventario:productos")

    return render(request, "inventario/editar_producto.html", {
        "producto": producto,
        "receta": producto.receta_mas_reciente,
        "tipos": ProductoInventario.TIPOS,
        "unidades": ProductoInventario.UNIDADES_BASE,
        "clasificaciones": ProductoInventario.CLASIFICACION_OPERATIVA,
    })


@login_required
def desactivar_producto_inventario(request, producto_id):
    empresa = obtener_empresa_usuario(request)

    producto = get_object_or_404(
        ProductoInventario,
        id=producto_id,
        empresa=empresa
    )

    from django.http import HttpResponseNotAllowed
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not request.user.has_perm("inventario.delete_productoinventario"):
        raise PermissionDenied
    producto.activo = False
    producto.save(update_fields=["activo"])

    messages.success(request, "Producto desactivado correctamente.")
    return redirect("inventario:productos")

@login_required
def generar_orden_compra_sugerida(request):
    empresa = obtener_empresa_usuario(request)

    if request.method == "POST":
        fecha_inicio = request.POST.get("fecha_inicio")
        fecha_fin = request.POST.get("fecha_fin")
        proveedor = request.POST.get("proveedor")
        observacion = request.POST.get("observacion")

        orden = OrdenCompra.objects.create(
            empresa=empresa,
            proveedor=proveedor,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
            observacion=observacion,
            creada_por=request.user,
            estado="borrador",
        )

        messages.success(
            request,
            f"Orden de compra {orden.numero} creada correctamente."
        )

        return redirect("inventario:detalle_orden_compra", orden.id)

    contexto = {
        "titulo": "Generar orden de compra sugerida",
        "empresa": empresa,
    }

    return render(request, "inventario/generar_orden_compra.html", contexto)


@login_required
def detalle_orden_compra(request, orden_id):
    empresa = obtener_empresa_usuario(request)

    orden = get_object_or_404(
        OrdenCompra,
        id=orden_id,
        empresa=empresa
    )

    detalles = orden.detalles.all()

    contexto = {
        "orden": orden,
        "detalles": detalles,
    }

    return render(request, "inventario/detalle_orden_compra.html", contexto)


@login_required
def registrar_movimiento_manual(request):
    empresa = obtener_empresa_usuario(request)

    productos = ProductoInventario.objects.filter(
        empresa=empresa,
        activo=True
    ).order_by("nombre")

    if request.method == "POST":
        producto = get_object_or_404(
            ProductoInventario,
            id=request.POST.get("producto_id"),
            empresa=empresa
        )

        tipo = request.POST.get("tipo")
        cantidad = convertir_decimal(request.POST.get("cantidad"), "0")
        from .units import convertir
        from django.core.exceptions import ValidationError
        from decimal import ROUND_HALF_UP
        try:
            cantidad = (convertir(cantidad, request.POST.get("unidad_cantidad") or producto.unidad_medida, producto.unidad_medida)
                + convertir(convertir_decimal(request.POST.get("cantidad_adicional"), "0"), request.POST.get("unidad_adicional") or producto.unidad_medida, producto.unidad_medida)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("inventario:registrar_movimiento_manual")
        costo_unitario = convertir_decimal(request.POST.get("costo_unitario"), "0")
        referencia = request.POST.get("referencia", "").strip()
        observacion = request.POST.get("observacion", "").strip()

        if cantidad <= 0:
            messages.error(request, "La cantidad debe ser mayor que cero.")
            return redirect("inventario:registrar_movimiento_manual")

        _movimiento_desde_vista(request,
            empresa=empresa,
            producto=producto,
            tipo=tipo,
            cantidad=cantidad,
            costo_unitario=costo_unitario,
            fecha=timezone.localdate(),
            referencia=referencia,
            observacion=observacion,
            usuario=request.user,
        )

        messages.success(request, "Movimiento registrado correctamente.")
        return redirect("inventario:movimientos")

    return render(request, "inventario/registrar_movimiento.html", {
        "productos": productos,
        "unidades": [(codigo, etiqueta) for codigo, etiqueta in ProductoInventario.UNIDADES_BASE if codigo in {"lb", "oz", "g", "kg", "ml", "litro", "fl_oz", "gal_us", "unidad", "docena"}],
    })


@login_required
def kardex_producto(request, producto_id):
    empresa = obtener_empresa_usuario(request)
    if not empresa:
        raise PermissionDenied
    producto = get_object_or_404(ProductoInventario, pk=producto_id, empresa=empresa)
    # Lectura sin reservar inventario ni generar movimientos.
    movimientos = MovimientoInventario.objects.filter(
        empresa=empresa, producto=producto,
    ).select_related("usuario", "orden_produccion").annotate(variacion=cantidad_con_signo()).order_by("fecha", "id")
    # Calcular antes de paginar: una segunda página nunca empieza en cero.
    apertura = movimientos.values_list("saldo_anterior", flat=True).first()
    movimientos = movimientos.annotate(acumulado=models.Window(
        expression=Sum(cantidad_con_signo()), order_by=["fecha", "id"],
    ))
    pagina = Paginator(movimientos, 40).get_page(request.GET.get("page"))
    filas = [{
        "movimiento": m, "entrada": max(m.variacion, 0), "salida": max(-m.variacion, 0),
        "balance": (apertura or Decimal(0)) + m.acumulado,
    } for m in pagina]
    return render(request, "inventario/kardex_producto.html", {
        "empresa": empresa, "producto": producto, "filas": filas, "pagina": pagina, "apertura": apertura,
    })



@login_required
def eliminar_orden_compra(request, orden_id):
    empresa = obtener_empresa_usuario(request)

    orden = get_object_or_404(
        OrdenCompra,
        id=orden_id,
        empresa=empresa
    )

    if orden.inventario_actualizado:
        messages.error(
            request,
            "No se puede eliminar una orden ya recibida porque actualizó el inventario."
        )
        return redirect("inventario:detalle_orden_compra", orden.id)

    orden.delete()

    messages.success(request, "Orden de compra eliminada correctamente.")
    return redirect("inventario:ordenes_compra")


for _legacy_mutation in (
    "generar_orden_compra_sugerida", "calcular_orden_compra",
    "actualizar_detalle_orden", "eliminar_detalle_orden",
    "agregar_producto_manual_orden", "eliminar_orden_compra",
):
    globals()[_legacy_mutation] = _bloquear_mutacion_orden_legada(globals()[_legacy_mutation])
