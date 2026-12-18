from . import support_views
from django.urls import path
from django.http import HttpResponse
from . import views


# ==========================
# FALLBACK
# ==========================
def vista_no_disponible(request, *args, **kwargs):
    return HttpResponse(
        "Vista no disponible o no encontrada en views.py",
        status=404
    )


# ==========================
# FUNCIÓN DINÁMICA
# ==========================
def obtener_vista(nombre):
    return getattr(views, nombre, vista_no_disponible)


urlpatterns = [

    path(
        "sastre-admin/empresas/<int:empresa_id>/entrar/",
        support_views.soporte_entrar_empresa,
        name="soporte_entrar_empresa",
    ),
    path(
        "sastre-admin/salir-empresa/",
        support_views.soporte_salir_empresa,
        name="soporte_salir_empresa",
    ),

    path(
        "sastre-admin/",
        support_views.soporte_login,
        name="soporte_login",
    ),
    path(
        "sastre-admin/logout/",
        support_views.soporte_logout,
        name="soporte_logout",
    ),

    path(
        "sastre-admin/empresas/<int:empresa_id>/modulos/",
        support_views.soporte_empresa_modulos,
        name="soporte_empresa_modulos",
    ),
    path(
        "sastre-admin/empresas/<int:empresa_id>/vincular-operativa/",
        support_views.soporte_vincular_empresa_operativa,
        name="soporte_vincular_empresa_operativa",
    ),
    path(
        "sastre-admin/empresas/<int:empresa_id>/plan/",
        support_views.soporte_empresa_plan,
        name="soporte_empresa_plan",
    ),
    path(
        "sastre-admin/empresas/<int:empresa_id>/usuarios/<int:perfil_id>/",
        support_views.soporte_usuario_detalle,
        name="soporte_usuario_detalle",
    ),

    # Centro de Administración y Soporte SASTRE
    path(
        "sastre-admin/empresas/",
        support_views.soporte_empresas,
        name="soporte_empresas",
    ),
    path(
        "sastre-admin/empresas/<int:empresa_id>/",
        support_views.soporte_empresa_detalle,
        name="soporte_empresa_detalle",
    ),
    path(
        "sastre-admin/empresas/<int:empresa_id>/accion/",
        support_views.soporte_empresa_accion,
        name="soporte_empresa_accion",
    ),
    path(
        "sastre-admin/empresas/<int:empresa_id>/usuarios/<int:perfil_id>/accion/",
        support_views.soporte_usuario_accion,
        name="soporte_usuario_accion",
    ),

    # ================= DASHBOARD =================
    path('', obtener_vista('inicio'), name='inicio'),

    # ================= CENTROS =================
    path('carga-centros/', obtener_vista('pantalla_carga_centros'), name='carga_centros'),
    path('centros/', obtener_vista('pantalla_carga_centros'), name='lista_centros'),
    path('cargar-centros/', obtener_vista('cargar_centros_excel'), name='cargar_centros_excel'),
    path('plantilla-centros/', obtener_vista('descargar_plantilla_centros'), name='plantilla_centros'),

    path('centros/crear/', obtener_vista('crear_centro'), name='crear_centro'),
    path('centros/editar/<int:centro_id>/', obtener_vista('editar_centro'), name='editar_centro'),
    path('centros/eliminar/<int:centro_id>/', obtener_vista('eliminar_centro'), name='eliminar_centro'),

    path('centros/mapa/', obtener_vista('mapa_centros'), name='mapa_centros'),
    path('centros/mapa/actualizar-ubicacion/', obtener_vista('actualizar_ubicacion_centro'), name='actualizar_ubicacion_centro'),

    # ================= MENÚ =================
    path('carga-menu/', obtener_vista('pantalla_carga_menu'), name='carga_menu'),
    path('cargar-menu/', obtener_vista('cargar_menu_excel'), name='cargar_menu_excel'),
    path('plantilla-menu/', obtener_vista('descargar_plantilla_menu'), name='plantilla_menu'),

    path('menu/crear/', obtener_vista('crear_menu_diario'), name='crear_menu_diario'),
    path('menu/editar/<int:menu_id>/', obtener_vista('editar_menu_diario'), name='editar_menu_diario'),
    path('menu/eliminar/<int:menu_id>/', obtener_vista('eliminar_menu_diario'), name='eliminar_menu_diario'),
    path('menu/planificacion/', obtener_vista('planificacion_menu_escolar'), name='planificacion_menu_escolar'),
    path('menu/planificacion/calendarios/analizar/', obtener_vista('subir_analizar_calendario'), name='subir_analizar_calendario'),
    path('menu/planificacion/calendarios/<int:calendario_id>/reanalizar/', obtener_vista('reanalizar_calendario'), name='reanalizar_calendario'),
    path('menu/planificacion/calendarios/crear/', obtener_vista('crear_calendario_escolar_planificacion'), name='crear_calendario_escolar_planificacion'),
    path('menu/planificacion/calendarios/<int:calendario_id>/activar/', obtener_vista('activar_calendario_escolar_planificacion'), name='activar_calendario_escolar_planificacion'),
    path('menu/planificacion/calendarios/plantilla.xlsx', obtener_vista('descargar_plantilla_calendario_oficial'), name='descargar_plantilla_calendario_oficial'),
    path('menu/planificacion/calendarios/<int:calendario_id>/cargar-fechas/', obtener_vista('cargar_fechas_calendario_oficial'), name='cargar_fechas_calendario_oficial'),
    path('menu/planificacion/dias/<int:dia_id>/clasificar/', obtener_vista('clasificar_dia_calendario'), name='clasificar_dia_calendario'),
    path('menu/planificacion/programas/crear/', obtener_vista('crear_programa_menu'), name='crear_programa_menu'),
    path('menu/planificacion/programas/<int:programa_id>/versiones/crear/', obtener_vista('crear_version_programa_menu'), name='crear_version_programa_menu'),
    path('menu/planificacion/versiones/<int:version_id>/analizar/', obtener_vista('analizar_version_programa_menu'), name='analizar_version_programa_menu'),
    path('menu/planificacion/versiones/<int:version_id>/aplicar-documento/', obtener_vista('aplicar_documento_programa_menu'), name='aplicar_documento_programa_menu'),
    path('menu/planificacion/versiones/<int:version_id>/items/', obtener_vista('guardar_item_ciclo_menu'), name='guardar_item_ciclo_menu'),
    path('menu/planificacion/versiones/<int:version_id>/activar/', obtener_vista('activar_version_programa_menu'), name='activar_version_programa_menu'),
    path('menu/planificacion/versiones/<int:version_id>/eliminar/', obtener_vista('eliminar_version_programa_menu'), name='eliminar_version_programa_menu'),
    path('menu/planificacion/asignaciones/crear/', obtener_vista('asignar_programa_centro'), name='asignar_programa_centro'),
    path('menu/planificacion/asignaciones/<int:asignacion_id>/editar/', obtener_vista('editar_asignacion_programa_centro'), name='editar_asignacion_programa_centro'),
    path('menu/planificacion/asignaciones/<int:asignacion_id>/eliminar/', obtener_vista('eliminar_asignacion_programa_centro'), name='eliminar_asignacion_programa_centro'),
    path('menu/planificacion/asignaciones/<int:asignacion_id>/calendarios/<int:calendario_id>/generar/', obtener_vista('generar_programacion_menu'), name='generar_programacion_menu'),
    path('menu/planificacion/exportar.xlsx', obtener_vista('exportar_programacion_excel'), name='exportar_programacion_excel'),
    path('menu/planificacion/exportar.pdf', obtener_vista('exportar_programacion_pdf'), name='exportar_programacion_pdf'),

    # ================= CONDUCES =================
    path('generar-conduces/', obtener_vista('generar_conduces_automaticos'), name='generar_conduces'),

    path('buscar-conduces/', obtener_vista('buscar_conduces'), name='buscar_conduces'),
    path('acciones-conduces/', obtener_vista('acciones_conduces'), name='acciones_conduces'),

    path('conduce/<int:conduce_id>/vista/', obtener_vista('vista_conduce'), name='vista_conduce'),
    path('conduce/<int:conduce_id>/editar/', obtener_vista('editar_conduce'), name='editar_conduce'),
    path('conduce/<int:conduce_id>/anular/', obtener_vista('anular_conduce'), name='anular_conduce'),
    path('conduce/<int:conduce_id>/eliminar/', obtener_vista('eliminar_conduce'), name='eliminar_conduce'),
    path('conduce/<int:conduce_id>/pdf/', obtener_vista('visualizar_pdf_conduce'), name='visualizar_pdf_conduce'),

    # ================= REPORTES =================
    path('relacion-diaria/pdf/', obtener_vista('generar_relacion_diaria_pdf'), name='generar_relacion_diaria_pdf'),
    path('relacion-general/pdf/', obtener_vista('generar_relacion_general_pdf'), name='generar_relacion_general_pdf'),

    # ================= FACTURACIÓN =================
    path('facturacion/', obtener_vista('facturacion'), name='facturacion'),
    path('facturacion/generar/', obtener_vista('generar_factura'), name='generar_factura'),

    path('facturacion/<int:factura_id>/pdf/', obtener_vista('pdf_factura'), name='pdf_factura'),
    path('facturacion/<int:factura_id>/editar/', obtener_vista('editar_factura'), name='editar_factura'),
    path('facturacion/<int:factura_id>/anular/', obtener_vista('anular_factura'), name='anular_factura'),
    path('facturacion/<int:factura_id>/eliminar/', obtener_vista('eliminar_factura'), name='eliminar_factura'),

    path('facturacion/productos/crear/', obtener_vista('crear_producto_facturacion'), name='crear_producto_facturacion'),
    path('facturacion/productos/<int:producto_id>/editar/', obtener_vista('editar_producto_facturacion'), name='editar_producto_facturacion'),
    path('facturacion/productos/<int:producto_id>/eliminar/', obtener_vista('eliminar_producto_facturacion'), name='eliminar_producto_facturacion'),

    path('facturacion/comprobantes/crear/', obtener_vista('crear_comprobante_fiscal'), name='crear_comprobante_fiscal'),
    path('facturacion/comprobantes/<int:comprobante_id>/editar/', obtener_vista('editar_comprobante'), name='editar_comprobante'),
    path('facturacion/comprobantes/<int:comprobante_id>/eliminar/', obtener_vista('eliminar_comprobante'), name='eliminar_comprobante'),
    path('facturacion/ncf/rango/', obtener_vista('crear_rango_ncf'), name='crear_rango_ncf'),

    # ================= CONFIGURACIÓN EMPRESA =================
    path('mi-empresa/', obtener_vista('mi_empresa'), name='mi_empresa'),
    path('mi-empresa/usuarios/crear/', obtener_vista('crear_usuario_empresa'), name='crear_usuario_empresa'),
    path('mi-empresa/usuarios/', obtener_vista('usuarios_roles_empresa'), name='usuarios_roles_empresa'),
    path('mi-empresa/usuarios/<int:perfil_id>/editar/', obtener_vista('editar_usuario_roles_empresa'), name='editar_usuario_roles_empresa'),
    path('mi-empresa/usuarios/<int:perfil_id>/estado/', obtener_vista('cambiar_estado_usuario_empresa'), name='cambiar_estado_usuario_empresa'),

    # ================= CARTAS ADMINISTRATIVAS =================
    path('cartas/', obtener_vista('cartas_administrativas'), name='cartas_administrativas'),
    path('cartas/generar-pdf/', obtener_vista('generar_carta_pdf'), name='generar_carta_pdf'),

    # ================= NOTA ACLARATORIA =================
    path("nota-aclaratoria/pdf/", views.generar_nota_aclaratoria_pdf, name="generar_nota_aclaratoria_pdf"),
path(
    "nota-aclaratoria/preparar/",
    views.preparar_nota_aclaratoria,
    name="preparar_nota_aclaratoria"
),

path(
    "calendario-escolar/",
    views.calendario_escolar,
    name="calendario_escolar"
),

path(
    "calendario-escolar/agregar/",
    views.agregar_dia_no_docencia,
    name="agregar_dia_no_docencia"
),

path(
    "calendario-escolar/editar/<int:dia_id>/",
    views.editar_dia_no_docencia,
    name="editar_dia_no_docencia"
),
    
    # ================= AUTENTICACIÓN =================
    path('registro/', obtener_vista('registro'), name='registro'),
    path('verificar-correo/', obtener_vista('verificar_correo'), name='verificar_correo'),
    path('reenviar-codigo/', obtener_vista('reenviar_codigo_correo'), name='reenviar_codigo_correo'),
    path('login/', obtener_vista('login_usuario'), name='login_usuario'),
    path('logout/', obtener_vista('logout_usuario'), name='logout_usuario'),
    path('cuenta/estado/', obtener_vista('cuenta_estado'), name='cuenta_estado'),
]


# ===== MOTOR DOCUMENTAL SASTRE 02 =====

urlpatterns += [
    path(
        "documentos-institucionales/",
        views.documentos_institucionales,
        name="documentos_institucionales",
    ),
    path(
        "documentos-institucionales/nuevo/",
        views.nuevo_documento_institucional,
        name="nuevo_documento_institucional",
    ),
    path(
        "documentos-institucionales/<int:documento_id>/editar/",
        views.editar_documento_institucional,
        name="editar_documento_institucional",
    ),
    path(
        "documentos-institucionales/<int:documento_id>/eliminar/",
        views.eliminar_documento_institucional,
        name="eliminar_documento_institucional",
    ),

    path(
        "documentos-institucionales/<int:documento_id>/finalizar/",
        views.finalizar_documento_institucional,
        name="finalizar_documento_institucional",
    ),

    path(
        "documentos-institucionales/<int:documento_id>/nueva-version/",
        views.duplicar_documento_institucional,
        name="duplicar_documento_institucional",
    ),

    path(
        "documentos-institucionales/<int:documento_id>/anular/",
        views.anular_documento_institucional,
        name="anular_documento_institucional",
    ),

    path(
        "documentos-institucionales/<int:documento_id>/word/descargar/",
        views.descargar_word_documento_institucional,
        name="descargar_word_documento_institucional",
    ),

    path(
        "documentos-institucionales/<int:documento_id>/pdf/",
        views.ver_pdf_documento_institucional,
        name="ver_pdf_documento_institucional",
    ),

    path(
        "documentos-institucionales/<int:documento_id>/pdf/descargar/",
        views.descargar_pdf_documento_institucional,
        name="descargar_pdf_documento_institucional",
    ),

]

# ===== FIN MOTOR DOCUMENTAL SASTRE 02 =====
