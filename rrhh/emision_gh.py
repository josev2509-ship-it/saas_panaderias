"""Solicitud, revisión, emisión única y descarga. Nunca se archiva desde una consulta."""
import hashlib
import hmac

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max, Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from auditoria.models import EventoAuditoria
from documentos.models import TipoDocumento
from documentos.services import crear_documento_asociado, documentos_visibles

from .access import gestion_humana_requerida, tiene_autorizacion_gestion_humana
from .catalogo_gh import CONTRATOS, EN_PREPARACION, TITULOS
from .documentos_gh import componer, relacion, sello
from .formularios_gh import DesignacionForm, PrepararGH, identificador
from .models import ConfiguracionDocumentalGH, Empleado, SolicitudDocumentoRRHH
from .pdf_gh import pdf_gh

PERMISOS_EXTRA = {
    "CONTRATO": "rrhh.view_contratoempleado", "TEMPORAL": "rrhh.view_contratoempleado",
    "ANEXO": "rrhh.view_descripcionpuesto", "REGALIA": "nomina.view_regaliapascual",
    "LIQUIDACION": "nomina.view_liquidacionlaboral",
    "CAPACITACION": "rrhh.view_participacioncapacitacion",
    "VACACIONES": "rrhh.view_solicitudvacacion", "LICENCIA": "rrhh.view_licenciaempleado",
    "EXPEDIENTE": "rrhh.view_documentoempleado",
}
TIPOS = dict(SolicitudDocumentoRRHH.TIPOS)
BASE = "rrhh.view_empleado", "nomina.view_plantilladocumentorrhh"
CREAR = "rrhh.add_solicituddocumentorrhh"
EDITAR = "rrhh.change_solicituddocumentorrhh"
EMITIR = "documentos.add_documento"


def permitir(request, *permisos):
    return all(tiene_autorizacion_gestion_humana(request, p) for p in permisos if p)


def exigir(request, *permisos):
    if not permitir(request, *permisos):
        raise PermissionDenied


def lectura(request, tipo):
    return tipo in TIPOS and permitir(request, *BASE, PERMISOS_EXTRA.get(tipo))


def documentos_de_personal(request, empresa, qs):
    """Misma decisión para el gestor documental, expediente y /media/, antes del storage."""
    from django.core.exceptions import PermissionDenied
    from django.db import models
    from django.db.models import Q
    from .access import gestion_humana_requerida

    personal = Q(content_type__app_label="rrhh", content_type__model="empleado")
    privado = Q(emision_gh__isnull=False) | (personal & Q(tipo_documento__codigo__istartswith="RRHH-"))
    if not getattr(request.user, "is_authenticated", False):
        return qs.exclude(privado)
    try:
        vigente = gestion_humana_requerida(BASE[0])(lambda r: r.empresa_operativa.pk)(request)
    except PermissionDenied:
        return qs.exclude(privado)
    if vigente != empresa.pk or not permitir(request, "documentos.view_documento", *BASE):
        return qs.exclude(privado)
    permitidos = [t for t in TIPOS if lectura(request, t)]
    tipos = Q(tipo_documento__codigo__in=["RRHH-" + t for t in permitidos], tipo_documento__empresa=empresa)
    actual = Q(emision_gh__empresa=empresa, emision_gh__tipo__in=permitidos,
               emision_gh__empleado_id=models.F("object_id"), emision_gh__estado="GENERADO")
    historico = Q(emision_gh__isnull=True) & tipos
    autorizados = personal & Q(object_id__in=Empleado.objects.filter(empresa=empresa).values("pk"))
    if not request.user.is_superuser:
        autorizados &= Q(confidencial=False) | Q(creado_por=request.user)
    return qs.filter(~privado | (autorizados & (actual | historico)))


def solicitudes_visibles(request, empresa):
    """El HTML y el historial respetan la privacidad del original archivado.

    Los borradores conservan la lectura GH existente; una solicitud con PDF
    sólo es consultable cuando su documento también lo es. La subconsulta no
    abre archivos ni crea registros.
    """
    tipos = [tipo for tipo in TIPOS if lectura(request, tipo)]
    originales = documentos_visibles(request, empresa).order_by().values("pk")
    return SolicitudDocumentoRRHH.objects.filter(
        empresa=empresa, empleado__empresa=empresa, tipo__in=tipos,
    ).filter(Q(documento__isnull=True) | Q(documento_id__in=originales))


def evento(request, obj, accion, **ids):
    from .views import _audit
    _audit(request, obj, EventoAuditoria.Accion.EDITAR, accion, nuevos=ids)


def inicial(s):
    return dict(tipo=s.tipo, empleado=s.empleado_id, contrato=s.contrato_id,
                entidad_financiera=s.entidad_financiera_id, destinatario=s.destinatario,
                pais_destino=s.pais_destino, proposito=s.proposito,
                curso=s.preparacion.get("curso"), regalia=s.preparacion.get("regalia"), aprobacion=s.preparacion.get("aprobacion"),
                liquidacion=s.preparacion.get("liquidacion"), **s.preparacion.get("datos", {}))


def congelar(s, ctx):
    return {"lugar_trabajo": s.empleado.centro.nombre, "destinatario": s.destinatario,
            "pais": s.pais_destino, "proposito": s.proposito, "empleado": str(s.empleado), "puesto": s.empleado.puesto.nombre,
            "departamento": s.empleado.departamento.nombre, "centro": s.empleado.centro.nombre,
            "entidad": s.entidad_financiera.nombre if s.entidad_financiera_id else "",
            "modelo": ctx["modelo"], "documental": ctx, "huella": sello(ctx)}


def guardar(request, form, empresa, original):
    data = form.cleaned_data
    empleado = get_object_or_404(Empleado.objects.select_for_update(), pk=data["empleado"].pk, empresa=empresa)
    if original:
        s = get_object_or_404(SolicitudDocumentoRRHH.objects.select_for_update(), pk=original.pk,
                              empresa=empresa, empleado=empleado, tipo=data["tipo"])
        if s.estado != "BORRADOR" or s.documento_id or "documental" not in s.snapshot:
            raise ValidationError("Conserve el original. Prepare una nueva solicitud.")
        if request.POST.get("edicion") != s.snapshot.get("huella"):
            raise ValidationError("Otra persona actualizó este borrador. Vuelva a consultarlo.")
    else:
        s = SolicitudDocumentoRRHH(empresa=empresa, tipo=data["tipo"], empleado=empleado)
        versiones = SolicitudDocumentoRRHH.objects.filter(empleado=empleado, empresa=empresa, tipo=s.tipo)
        s.version = (versiones.aggregate(ultima=Max("version"))["ultima"] or 0) + 1
        s.numero = f"GH-{s.tipo}-{empleado.pk}-V{s.version:03d}"
    for k in ("destinatario", "pais_destino", "entidad_financiera", "proposito", "contrato"):
        setattr(s, k, data.get(k) or (None if k in ("entidad_financiera", "contrato") else ""))
    if s.contrato_id and s.contrato.firmado:
        raise ValidationError("Contrato firmado: use el original privado o prepare una nueva versión.")
    p = s.preparacion = {
        "datos": form.datos(), "preparado_por": request.user.pk, "fecha": timezone.now().isoformat(),
        "confirmado": bool(data.get("confirmar")), "responsable": request.user.get_full_name().strip(),
    }
    for key in ("aprobacion", "liquidacion", "regalia", "curso"):
        if data.get(key):
            p[key] = data[key].pk
    if s.tipo == "TEMPORAL" and data.get("revisar"):
        exigir(request, "rrhh.change_contratoempleado")
        p.update(revision_por=request.user.pk, revision_en=p["fecha"])
    s.save()
    ctx = componer(s, empresa)
    s.snapshot = congelar(s, ctx)
    s.save(update_fields=["snapshot"])
    evento(request, s, "Preparación documental GH.", version=s.version, contrato=s.contrato_id)
    return s


@login_required
@gestion_humana_requerida("rrhh.view_empleado")
@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
def centro(request):
    empresa = request.empresa_operativa
    opciones = [(k, v) for k, v in TIPOS.items() if lectura(request, k)]
    if not opciones:
        raise PermissionDenied
    base = solicitudes_visibles(request, empresa).select_related("empleado")
    s = None
    if "solicitud" in request.GET:
        s = get_object_or_404(base, pk=identificador(request.GET.get("solicitud")))
    ctx = None
    if s and s.snapshot.get("documental"):
        ctx = s.snapshot["documental"]
        if (ctx["empresa_id"], ctx["empleado"]["id"], ctx["tipo"]) != (empresa.pk, s.empleado_id, s.tipo):
            raise Http404
    editing = s and request.GET.get("editar") == "1"
    if editing and (s.estado != "BORRADOR" or not ctx or s.documento_id):
        return HttpResponse("Esta versión es de solo lectura.", status=409)
    if s and request.method == "POST" and not editing:
        return HttpResponseBadRequest("Use la acción de edición en el borrador.")
    if editing:
        exigir(request, EDITAR)
    valores = inicial(s) if editing else request.GET
    post = request.method == "POST"
    if post:
        exigir(request, EDITAR if editing else CREAR)
        if not lectura(request, request.POST.get("tipo")):
            raise PermissionDenied
    consulta = request.POST if post else valores
    if consulta.get("tipo") and consulta["tipo"] not in dict(opciones):
        raise PermissionDenied
    if consulta.get("empleado") and not Empleado.objects.filter(
        pk=identificador(consulta["empleado"]), empresa=empresa
    ).exists():
        raise Http404
    form = PrepararGH(request.POST if post else None, empresa=empresa, consulta=consulta, initial=valores)
    form.fields["tipo"].choices = [("", "Elija un documento"), *opciones]
    if not permitir(request, "rrhh.change_contratoempleado"):
        form.fields.pop("revisar", None)
        if post and request.POST.get("revisar"):
            raise PermissionDenied
    if post and form.is_valid():
        try:
            with transaction.atomic():
                obj = guardar(request, form, empresa, s)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect(f"{request.path}?solicitud={obj.pk}")
    if not post and form.seleccion and not s:
        e = form.seleccion
        for campo, valor in (
            ("empleado_domicilio", e.direccion), ("medio_pago", e.forma_pago),
            ("supervision_cargo", e.supervisor.puesto.nombre if e.supervisor_id
             and e.supervisor.empresa_id == empresa.pk and e.supervisor.puesto.empresa_id == empresa.pk else ""),
        ):
            if campo in form.fields:
                form.initial.setdefault(campo, valor)
    autor = permitir(request, EDITAR, EMITIR)
    if s and s.tipo in CONTRATOS:
        autor = autor and permitir(request, "rrhh.change_contratoempleado")
    from django.core.paginator import Paginator
    recientes = Paginator(base.defer("snapshot", "preparacion").order_by("-pk"), 20).get_page(request.GET.get("pagina"))
    return render(request, "rrhh/documentos.html", {
        "form": form, "solicitud": s, "contenido": ctx, "editando": editing,
        "puede_preparar": permitir(request, CREAR), "puede_corregir": permitir(request, EDITAR),
        "puede_designar": permitir(request, "rrhh.change_configuraciondocumentalgh"),
        "puede_emitir": autor, "recientes": recientes,
        "en_preparacion": EN_PREPARACION, "fuentes": form.seleccion,
        "catalogo": TITULOS,
    })


@login_required
@gestion_humana_requerida("rrhh.change_configuraciondocumentalgh")
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def configurar(request):
    empresa = request.empresa_operativa
    previa = ConfiguracionDocumentalGH.objects.filter(empresa=empresa)
    if request.method == "POST":
        type(empresa).objects.select_for_update().get(pk=empresa.pk)
    conf = previa.first() or ConfiguracionDocumentalGH(empresa=empresa)
    form = DesignacionForm(request.POST if request.method == "POST" else None, instance=conf, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        form.save()
        evento(request, conf, "Designación de responsable documental GH.", encargado=conf.encargado_id)
        messages.success(request, "Se actualizó la designación documental de esta empresa.")
        return redirect("rrhh:configuracion")
    return render(request, "rrhh/form.html", {"form": form, "titulo": "Firma documental de Gestión Humana",
                                             "volver_url": reverse("rrhh:configuracion")})



def adjunto(s, request):
    if not s.documento_id or s.estado != "GENERADO":
        raise Http404
    doc = get_object_or_404(documentos_visibles(request, s.empresa), pk=s.documento_id,
                            empresa=s.empresa, content_type__app_label="rrhh",
                            content_type__model="empleado", object_id=s.empleado_id)
    if doc.tipo_documento_id and doc.tipo_documento.empresa_id != s.empresa_id:
        raise Http404
    try:
        with doc.archivo.open("rb") as archivo:
            pdf = archivo.read()
    except OSError as exc:
        raise Http404 from exc
    if not hmac.compare_digest(hashlib.sha256(pdf).hexdigest(), s.snapshot["sha256"]):
        raise Http404
    return pdf


def emitir(request, original):
    """El bloqueo de la solicitud serializa el doble envío, incluso entre procesos."""
    empresa = request.empresa_operativa
    exigir(request, EDITAR, EMITIR)
    with transaction.atomic():
        s = get_object_or_404(SolicitudDocumentoRRHH.objects.select_for_update(),
                              empresa=empresa, pk=original.pk, empleado=original.empleado, tipo=original.tipo)
        if s.documento_id:
            return s
        if "documental" not in s.snapshot or s.estado != "BORRADOR":
            raise ValidationError("No hay borrador revisable. No se reconstruye un original antiguo.")
        if not request.POST.get("revision") or not hmac.compare_digest(
            s.snapshot["huella"].encode(), request.POST["revision"].encode()
        ):
            raise ValidationError("Abra la vista previa y confirme la versión revisada.")
        if s.tipo in CONTRATOS:
            exigir(request, "rrhh.change_contratoempleado")
        if s.tipo == "TEMPORAL" and not s.preparacion.get("revision_por"):
            raise ValidationError("Falta la revisión de la modalidad temporal.")
        actual = componer(s, empresa)
        if actual["alertas"]:
            raise ValidationError(actual["alertas"])
        if sello(actual) != s.snapshot["huella"] or sello(s.snapshot["documental"]) != sello(actual):
            raise ValidationError("Cambió el expediente, la configuración o la plantilla. Prepare y revise el nuevo contenido.")
        pdf = pdf_gh(s.snapshot["documental"])
        clase, _ = TipoDocumento.objects.get_or_create(
            empresa=empresa, codigo="RRHH-" + s.tipo, defaults={"nombre": TIPOS[s.tipo]},
        )
        if not clase.activo:
            raise ValidationError("Tipo documental inactivo en el expediente digital.")
        doc = crear_documento_asociado(
            empresa=empresa, objeto=s.empleado, usuario=request.user, request=request,
            archivo=ContentFile(pdf, name=f"gh-{s.tipo.lower()}-{s.pk}-v{s.version}.pdf"),
            titulo=f"{s.get_tipo_display()} · {s.numero}"[:200], tipo_documento=clase, confidencial=True,
        )
        s.documento = doc
        s.emitido_por = request.user
        s.emitido_en = timezone.now()
        s.estado = "GENERADO"
        s.snapshot = dict(s.snapshot, sha256=hashlib.sha256(pdf).hexdigest(), documento=doc.pk,
                          emisor=request.user.pk, emitido_en=s.emitido_en.isoformat())
        s.save(update_fields=("documento", "estado", "snapshot", "emitido_por", "emitido_en"))
        evento(request, s, "Emisión documental GH · archivo privado.", documento_id=doc.pk,
               version=s.version, huella=s.snapshot["sha256"])
        return s


def respuesta_pdf(data, nombre, descargar=False):
    modo = "attachment" if descargar else "inline"
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'{modo}; filename="{nombre}.pdf"'
    response["X-Content-Type-Options"] = "nosniff"
    patch_cache_control(response, private=True, no_store=True)
    return response


def informativo(empresa, tipo, aviso):
    """El enlace anterior no elige ningún contrato ni crea una solicitud."""
    from .documentos_gh import membrete
    from .contenido_gh import fecha
    faltas = [aviso]
    cab, logo = membrete(empresa, faltas)
    ctx = dict(membrete=cab, logo=logo, titulo=TIPOS[tipo],
               numero="Sin emitir", version=1, lugar_fecha=fecha(timezone.localdate()), alertas=faltas,
               bloques=[("texto", "Acceda a Gestión Humana → Documentos y cartas. "
                          "Prepare una nueva solicitud para revisar el documento completo.")])
    return respuesta_pdf(pdf_gh(ctx, borrador=True), "preparacion")


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@csrf_protect
def documento(request, empleado_id, tipo):
    empresa = request.empresa_operativa
    if tipo not in TIPOS:
        raise Http404
    if not lectura(request, tipo):
        raise PermissionDenied
    empleado = get_object_or_404(Empleado, empresa=empresa, pk=empleado_id)
    if "solicitud" not in request.GET:
        if request.method == "POST":
            return HttpResponseBadRequest("Seleccione una versión revisada desde Documentos y cartas.")
        return informativo(empresa, tipo, "Sin solicitud seleccionada. Elija el expediente y sus datos.")
    s = get_object_or_404(solicitudes_visibles(request, empresa), tipo=tipo, empleado=empleado,
                          pk=identificador(request.GET["solicitud"]))
    if request.method == "POST":
        try:
            emitir(request, s)
        except ValidationError as exc:
            return HttpResponse("; ".join(exc.messages), status=409, content_type="text/plain; charset=utf-8")
        return redirect(reverse("rrhh:documentos_centro") + f"?solicitud={s.pk}")
    if s.documento_id:
        return respuesta_pdf(adjunto(s, request), f"GH-{s.pk}-v{s.version}", request.GET.get("download") == "1")
    if not s.snapshot.get("documental") or s.estado != "BORRADOR":
        return HttpResponse("Registro anterior sin original vinculado. Consulte el archivo privado del expediente. "
                            "No se reconstruirá con datos actuales.", status=409)
    ctx = s.snapshot["documental"]
    if not hmac.compare_digest(sello(ctx), s.snapshot["huella"]) or (
        ctx["empresa_id"], ctx["empleado"]["id"], ctx["tipo"]
    ) != (empresa.pk, empleado.pk, tipo):
        raise Http404
    return respuesta_pdf(pdf_gh(ctx, borrador=bool(ctx["alertas"])), "revision")
