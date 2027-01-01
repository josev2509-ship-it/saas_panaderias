from django.contrib import admin
from django.urls import path, include, re_path
from django.contrib.auth import views as auth_views
from django.conf import settings
from django.conf.urls.static import static
from .media_views import protected_media
from conduces.auth_views import SastrePasswordResetView

urlpatterns = [
    path("_sedl/catalog/", include("design_system.urls")),
    path("workflow/", include("workflow.urls")),
    path("compras/", include("compras.urls")),
    path("catalogos/", include("catalogos.urls")),
    path("core/", include("core.urls")),
    path("admin/", admin.site.urls),

    # App principal
    path("", include("conduces.urls")),

    # Inventario
    path("inventario/", include("inventario.urls")),

    # Contabilidad
    path("contabilidad/", include("contabilidad.urls")),

    # Comercial
    path("comercial/", include("comercial.urls")),

    # Documentos protegidos
    path("documentos/", include("documentos.urls")),
    path("rrhh/nomina/", include("nomina.urls")),
    path("rrhh/", include("rrhh.urls")),

    # 🔐 RESET DE CONTRASEÑA
    path(
        "password-reset/",
        SastrePasswordResetView.as_view(),
        name="password_reset"
    ),

    path(
        "password-reset/done/",
        auth_views.PasswordResetDoneView.as_view(),
        name="password_reset_done"
    ),

    path(
        "reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(),
        name="password_reset_confirm"
    ),

    path(
        "reset/done/",
        auth_views.PasswordResetCompleteView.as_view(),
        name="password_reset_complete"
    ),
]

# MEDIA FILES
if settings.DEBUG:
    # Ni siquiera el servidor de desarrollo debe servir comprobantes privados como estáticos.
    urlpatterns += [
        re_path(r"^media/(?P<media_path>(?:documentos|nomina|rrhh/documentos|comercial/notas)/.+)$", protected_media),
    ]
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )
else:
    urlpatterns += [
        path("media/<path:media_path>", protected_media, name="protected_media"),
    ]
