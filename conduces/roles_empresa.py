from dataclasses import dataclass

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from auditoria.services import registrar_evento
from .models import AsignacionRolEmpresa, PerfilUsuario
from .tenant_context import empresa_operativa_desde_saas


@dataclass(frozen=True)
class RolEmpresa:
    codigo: str
    nombre: str
    descripcion: str
    permisos: tuple[str, ...]
    modulos: tuple[str, ...] = ()


def _crud(app, modelos, acciones=("view", "add", "change")):
    return tuple(f"{app}.{accion}_{modelo}" for modelo in modelos for accion in acciones)


ROLES_EMPRESA = (
    RolEmpresa("vista_general", "Vista General — Todas las Áreas", "Consulta transversal sin edición ni datos administrativos sensibles.", (
        "comercial.view_cliente", "comercial.view_pedido", "comercial.view_facturaventa",
        "comercial.view_cotizacionventa", "comercial.view_despachocomercial",
        "comercial.view_entregacomercial", "comercial.view_rutacomercial",
        "inventario.view_productoinventario", "inventario.view_ordenproduccion",
        "inventario.view_planproduccion", "inventario.view_recetaproduccion",
        "conduces.view_conduce", "rrhh.view_departamento", "rrhh.view_puesto",
        "contabilidad.view_asientocontable", "contabilidad.view_cuentacontable",
    )),
    RolEmpresa("finanzas_facturacion", "Contabilidad, Finanzas y Facturación", "Operación financiera ordinaria; no autoriza anulaciones, reversos, cierres ni contabilización definitiva.", (
        "comercial.view_facturaventa", "comercial.add_facturaventa", "comercial.change_facturaventa",
        "comercial.view_detallefacturaventa", "comercial.add_detallefacturaventa", "comercial.change_detallefacturaventa",
        "comercial.emitir_factura_venta",
        "comercial.view_notacreditoventa", "comercial.add_notacreditoventa",
        "comercial.view_detallenotacreditoventa", "comercial.view_notadebitoventa",
        "comercial.add_notadebitoventa", "comercial.view_detallenotadebitoventa",
        "comercial.view_solicitudanulacionnotaventa", "comercial.solicitar_anulacion_nota",
        "comercial.view_cuentaporcobrar", "comercial.view_cuotacxc",
        "comercial.view_movimientocxc", "comercial.view_historialcxc",
        "comercial.view_recibocobro", "comercial.add_recibocobro", "comercial.change_recibocobro",
        "comercial.view_aplicacioncobro", "comercial.add_aplicacioncobro", "comercial.change_aplicacioncobro",
        "comercial.gestionar_cxc", "comercial.registrar_cobro", "comercial.exportar_cxc",
        "contabilidad.view_asientocontable", "contabilidad.add_asientocontable", "contabilidad.change_asientocontable",
        "contabilidad.view_lineaasientocontable", "contabilidad.add_lineaasientocontable", "contabilidad.change_lineaasientocontable",
        "contabilidad.view_diariocontable", "contabilidad.add_diariocontable", "contabilidad.change_diariocontable",
        "contabilidad.view_lotecontable", "contabilidad.add_lotecontable", "contabilidad.change_lotecontable",
        "contabilidad.view_cuentacontable", "contabilidad.view_factura606",
        "contabilidad.view_cuentaporpagarenterprise", "contabilidad.add_cuentaporpagarenterprise", "contabilidad.change_cuentaporpagarenterprise",
        "contabilidad.view_facturaproveedor", "contabilidad.add_facturaproveedor", "contabilidad.change_facturaproveedor",
        "contabilidad.view_solicitudpago", "contabilidad.add_solicitudpago", "contabilidad.change_solicitudpago",
        "contabilidad.view_ordenpago", "contabilidad.add_ordenpago", "contabilidad.change_ordenpago",
        "tesoreria.view_cuentabancariaempresa", "tesoreria.add_cuentabancariaempresa", "tesoreria.change_cuentabancariaempresa",
        "tesoreria.view_movimientotesoreria", "tesoreria.add_movimientotesoreria", "tesoreria.change_movimientotesoreria",
        "tesoreria.view_caja", "tesoreria.add_caja", "tesoreria.change_caja",
        "tesoreria.view_deposito", "tesoreria.add_deposito", "tesoreria.change_deposito",
        "tesoreria.view_cheque", "tesoreria.add_cheque", "tesoreria.change_cheque",
        "tesoreria.view_transferenciabancaria", "tesoreria.add_transferenciabancaria", "tesoreria.change_transferenciabancaria",
        "tesoreria.view_conciliacionbancaria", "tesoreria.add_conciliacionbancaria", "tesoreria.change_conciliacionbancaria",
    ), ("modulo_facturacion",)),
    RolEmpresa("administracion_empresa", "Administración de Empresa y Usuarios", "Gestiona datos, usuarios y roles exclusivamente de la empresa activa.", ()),
    RolEmpresa("conduces", "Gestión de Conduces", "Consulta, crea y actualiza conduces de la empresa.", _crud("conduces", ("conduce",)), ("modulo_conduces",)),
    RolEmpresa("inventario", "Inventario, Almacén y Materias Primas", "Catálogo, lotes, reservas y movimientos operativos de inventario.", _crud("inventario", ("productoinventario", "loteinventario", "reservainventario")), ("modulo_inventario",)),
    RolEmpresa("produccion", "Producción y Recetas", "Recetas, planes y órdenes de producción; no incluye autorizaciones excepcionales.", _crud("inventario", ("recetaproduccion", "planproduccion", "ordenproduccion")), ("modulo_inventario",)),
    RolEmpresa("comercial", "Comercial, Clientes y Pedidos", "Clientes, pedidos y actividad comercial ordinaria.", _crud("comercial", ("cliente", "pedido", "cotizacionventa")), ("modulo_facturacion",)),
    RolEmpresa("rrhh_nomina", "Recursos Humanos y Nómina", "Gestión operativa de empleados y nómina, sin administración global.", _crud("rrhh", ("empleado", "departamento", "puesto")) + _crud("nomina", ("nomina", "periodonomina")), ("modulo_nomina",)),
    RolEmpresa("distribucion", "Distribución, Rutas y Entregas", "Despachos, rutas, entregas y evidencias operativas.", _crud("comercial", ("despachocomercial", "entregacomercial", "rutacomercial")), ("modulo_rutas",)),
)

ROLES_POR_CODIGO = {rol.codigo: rol for rol in ROLES_EMPRESA}
NOMBRES_GRUPOS_GESTIONADOS = {rol.nombre for rol in ROLES_EMPRESA}


def roles_disponibles(empresa):
    if not empresa or not empresa.activa:
        return []
    operativa = empresa_operativa_desde_saas(empresa)
    if not operativa or not operativa.activa:
        return []
    return [rol for rol in ROLES_EMPRESA if not rol.modulos or all(getattr(operativa, m, False) for m in rol.modulos)]


def permisos_resueltos(rol):
    pares = [p.split(".", 1) for p in rol.permisos]
    q = Permission.objects.none()
    for app, codigo in pares:
        q = q | Permission.objects.filter(content_type__app_label=app, codename=codigo)
    permisos = list(q.distinct())
    if len(permisos) != len(set(rol.permisos)):
        encontrados = {f"{p.content_type.app_label}.{p.codename}" for p in permisos}
        raise ValidationError(f"Permisos inexistentes: {sorted(set(rol.permisos) - encontrados)}")
    return permisos


@transaction.atomic
def asignar_roles(*, actor, perfil, codigos, request=None):
    actor_perfil = PerfilUsuario.objects.select_for_update().get(user=actor, activo=True)
    perfil = PerfilUsuario.objects.select_for_update().select_related("user", "empresa").get(pk=perfil.pk)
    # Serializa los cambios administrativos del tenant para impedir que dos
    # solicitudes concurrentes retiren simultáneamente al último administrador.
    list(PerfilUsuario.objects.select_for_update().filter(empresa=perfil.empresa).values_list("pk", flat=True))
    actor_admin = actor_perfil.rol == "admin_empresa" or actor_perfil.asignaciones_roles.filter(
        codigo_rol="administracion_empresa"
    ).exists()
    if actor_perfil.empresa_id != perfil.empresa_id or not actor_admin:
        raise PermissionDenied
    disponibles = {r.codigo: r for r in roles_disponibles(perfil.empresa)}
    codigos = set(codigos)
    if not codigos <= disponibles.keys():
        raise PermissionDenied
    anteriores = set(perfil.asignaciones_roles.values_list("codigo_rol", flat=True))
    if "administracion_empresa" in anteriores and "administracion_empresa" not in codigos:
        otros = AsignacionRolEmpresa.objects.filter(empresa=perfil.empresa, codigo_rol="administracion_empresa", perfil__activo=True).exclude(perfil=perfil).exists()
        legacy = PerfilUsuario.objects.filter(empresa=perfil.empresa, rol="admin_empresa", activo=True).exclude(pk=perfil.pk).exists()
        if not (otros or legacy):
            raise ValidationError("No puede revocar el último administrador empresarial.")
    perfil.asignaciones_roles.exclude(codigo_rol__in=codigos).delete()
    for codigo in codigos:
        AsignacionRolEmpresa.objects.get_or_create(empresa=perfil.empresa, perfil=perfil, codigo_rol=codigo, defaults={"asignado_por": actor})
    for rol in ROLES_EMPRESA:
        grupo, _ = Group.objects.get_or_create(name=rol.nombre)
        grupo.permissions.set(permisos_resueltos(rol))
        if rol.codigo in codigos:
            perfil.user.groups.add(grupo)
        else:
            perfil.user.groups.remove(grupo)
    for cache in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(perfil.user, cache):
            delattr(perfil.user, cache)
    registrar_evento(empresa=empresa_operativa_desde_saas(perfil.empresa), usuario=actor, accion="EDITAR", modulo="administracion", descripcion=f"Roles actualizados para usuario {perfil.user_id}", objeto=perfil, request=request, datos_anteriores={"roles": sorted(anteriores)}, datos_nuevos={"roles": sorted(codigos)})
    return perfil


def tiene_rol_empresa(user, codigo, empresa_saas=None):
    if not getattr(user, "is_authenticated", False):
        return False
    return AsignacionRolEmpresa.objects.filter(perfil__user=user, perfil__activo=True, empresa=empresa_saas or None, codigo_rol=codigo).exists() if empresa_saas else AsignacionRolEmpresa.objects.filter(perfil__user=user, perfil__activo=True, codigo_rol=codigo).exists()
