from decimal import Decimal, InvalidOperation
import hashlib
from html import escape
from io import BytesIO
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from conduces.services import obtener_empresa_usuario
from core.application.operation_context import OperationContext
from comercial.application.financial_integration import (
    emitir_nota_credito_integrada,
    emitir_nota_debito_integrada,
)
from comercial.application.note_drafts import guardar_borrador_electronico
from comercial.application.note_cancellation import (
    autorizar_anulacion_nota,
    ejecutar_anulacion_nota,
    rechazar_anulacion_nota,
    solicitar_anulacion_nota,
)
from comercial.models import FacturaVenta, NotaCreditoVenta, NotaDebitoVenta, SolicitudAnulacionNotaVenta
from auditoria.models import EventoAuditoria


MODELOS = {"credito": NotaCreditoVenta, "debito": NotaDebitoVenta}


def _empresa(request):
    empresa = obtener_empresa_usuario(request)
    if not empresa:
        raise PermissionDenied
    return empresa


def _permiso(tipo, accion="view"):
    return f"comercial.{accion}_nota{'credito' if tipo == 'credito' else 'debito'}venta"


def _nota(empresa, tipo, pk):
    modelo = MODELOS.get(tipo)
    if not modelo:
        raise PermissionDenied
    return get_object_or_404(modelo.objects.select_related("factura", "factura__cliente", "moneda", "comprobante"), pk=pk, empresa=empresa)


def _marco_gubernamental(canvas, doc):
    canvas.saveState()
    canvas.setLineWidth(1)
    canvas.rect(.18 * inch, .18 * inch, letter[0] - .36 * inch, letter[1] - .36 * inch)
    canvas.restoreState()


def _pdf_gubernamental(story, *, nota, empresa, tipo, styles, gubernamental=True):
    titulo = f"NOTA DE {'CRÉDITO' if tipo == 'credito' else 'DÉBITO'}"
    if gubernamental:
        titulo += " GUBERNAMENTAL"
    direccion = ", ".join(filter(None, [empresa.direccion, empresa.ciudad])) or "—"
    emisor = [
        Paragraph(f"<b>{empresa.nombre}</b>", styles["Normal"]),
        Paragraph(direccion, styles["Normal"]),
        Paragraph(f"Teléfono: {empresa.telefono or '—'}", styles["Normal"]),
        Paragraph(f"RNC: {empresa.rnc or '—'}", styles["Normal"]),
        Paragraph(f"FECHA: {nota.fecha.strftime('%d/%m/%Y')}", styles["Normal"]),
    ]
    fiscal = [
        Paragraph(f"<b>{titulo}</b>", styles["Heading3"]),
        Paragraph(f"NCF: {nota.ncf or 'No aplica'}", styles["Normal"]),
        Paragraph(
            f"VÁLIDO HASTA: {nota.comprobante.fecha_validez.strftime('%d/%m/%Y') if nota.comprobante_id and nota.comprobante.fecha_validez else 'N/A'}",
            styles["Normal"],
        ),
        Paragraph(f"Modificación al NCF {nota.ncf_modificado or 'No aplica'}", styles["Normal"]),
    ]
    cabecera = Table([[emisor, fiscal]], colWidths=[4.05 * inch, 2.85 * inch])
    cabecera.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
    cliente = nota.factura.cliente
    cliente_nombre = cliente.razon_social or cliente.nombre_comercial or str(cliente)
    datos_cliente = Table(
        [["CLIENTE:", cliente_nombre], ["RNC:", cliente.rnc_cedula or "—"]],
        colWidths=[1.15 * inch, 5.75 * inch],
    )
    datos_cliente.setStyle(TableStyle([("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.extend([cabecera, Spacer(1, .28 * inch), datos_cliente])
    if not gubernamental:
        factura = nota.factura
        datos_documento = Table(
            [
                ["NÚMERO INTERNO DE NOTA:", nota.numero],
                ["FACTURA ORIGINAL:", factura.numero],
                ["NCF FACTURA ORIGINAL:", factura.ncf or nota.ncf_modificado or "No aplica"],
                ["FECHA FACTURA ORIGINAL:", factura.fecha.strftime("%d/%m/%Y")],
                ["MOTIVO DE MODIFICACIÓN:", Paragraph(escape(nota.motivo), styles["Normal"])],
            ],
            colWidths=[1.85 * inch, 5.05 * inch],
        )
        datos_documento.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        story.extend([Spacer(1, .16 * inch), datos_documento])
    story.append(Spacer(1, .32 * inch))

    filas = [["PRODUCTO", "CANTIDAD", "PRECIO SIN ITBIS", "VALOR RD$"]]
    for detalle in nota.detalles.all():
        valor_sin_itbis = detalle.subtotal_exento + detalle.subtotal_gravado
        filas.append([detalle.descripcion, str(detalle.cantidad), f"{detalle.precio_unitario:,.2f}", f"{valor_sin_itbis:,.2f}"])
    productos = Table(filas, repeatRows=1, colWidths=[2.4 * inch, 1.25 * inch, 1.75 * inch, 1.5 * inch])
    productos.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5e5e5")),
        ("GRID", (0, 0), (-1, -1), .65, colors.black),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("ALIGN", (-1, 1), (-1, -1), "RIGHT"),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("PADDING", (0, 0), (-1, -1), 5),
    ]))
    subtotal = nota.subtotal_exento + nota.subtotal_gravado
    totales = [
        ["SUB-TOTAL PRODUCTOS EXENTOS", f"{nota.subtotal_exento:,.2f}"],
        ["SUB-TOTAL PRODUCTOS GRAVADOS", f"{nota.subtotal_gravado:,.2f}"],
        ["SUB TOTAL", f"{subtotal:,.2f}"],
        ["ITBIS", f"{nota.impuesto:,.2f}"],
        ["TOTAL", f"{nota.total:,.2f}"],
    ]
    tabla_totales = Table(totales, colWidths=[5.4 * inch, 1.5 * inch])
    tabla_totales.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (1, 0), (1, -1), colors.HexColor("#dddddd")),
        ("BOX", (1, 0), (1, -1), .5, colors.black),
        ("INNERGRID", (1, 0), (1, -1), .35, colors.black),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("PADDING", (0, 0), (-1, -1), 7),
    ]))
    story.extend([
        productos,
        tabla_totales,
        Spacer(1, .38 * inch),
        Paragraph("<b>FIRMA Y SELLO DE LA EMPRESA</b>", styles["Normal"]),
    ])


def _tipo_comprobante(nota, tipo):
    if nota.ncf:
        return nota.ncf[:3].upper()
    if nota.factura.ncf.upper().startswith("E"):
        return "E34" if tipo == "credito" else "E33"
    if nota.factura.ncf:
        return "B04" if tipo == "credito" else "B03"
    return "SIN NCF"


def _estado_consulta(nota):
    solicitud = nota.solicitudes_anulacion.order_by("-pk").first()
    if solicitud and solicitud.estado in {"SOLICITADA", "AUTORIZADA"}:
        return "PENDIENTE_ANULACION", "Pendiente de anulación"
    return nota.estado, nota.get_estado_display()


def _historial_notas(request, tipo_inicial=""):
    empresa = _empresa(request)
    tipos = []
    if request.user.has_perm(_permiso("credito")):
        tipos.append(("credito", NotaCreditoVenta))
    if request.user.has_perm(_permiso("debito")):
        tipos.append(("debito", NotaDebitoVenta))
    if not tipos:
        raise PermissionDenied
    filtros = {
        "q": request.GET.get("q", "").strip(),
        "factura": request.GET.get("factura", "").strip(),
        "cliente": request.GET.get("cliente", "").strip(),
        "desde": request.GET.get("desde", "").strip(),
        "hasta": request.GET.get("hasta", "").strip(),
        "tipo": request.GET.get("tipo", tipo_inicial).strip().lower(),
        "comprobante": request.GET.get("comprobante", "").strip().upper(),
        "modalidad": request.GET.get("modalidad", "").strip().upper(),
        "estado": request.GET.get("estado", "").strip().upper(),
    }
    filas = []
    for tipo, Modelo in tipos:
        if filtros["tipo"] and filtros["tipo"] != tipo:
            continue
        qs = Modelo.objects.filter(empresa=empresa).select_related("factura", "factura__cliente").prefetch_related("solicitudes_anulacion")
        if filtros["q"]:
            qs = qs.filter(numero__icontains=filtros["q"]) | qs.filter(ncf__icontains=filtros["q"])
        if filtros["factura"]:
            qs = qs.filter(factura__numero__icontains=filtros["factura"])
        if filtros["cliente"]:
            qs = qs.filter(Q(factura__cliente__nombre_comercial__icontains=filtros["cliente"])|Q(factura__cliente__razon_social__icontains=filtros["cliente"])|Q(factura__cliente__rnc_cedula__icontains=filtros["cliente"])|Q(factura__cliente__codigo__icontains=filtros["cliente"]))
        if filtros["desde"]:
            qs = qs.filter(fecha__gte=filtros["desde"])
        if filtros["hasta"]:
            qs = qs.filter(fecha__lte=filtros["hasta"])
        if filtros["modalidad"]:
            qs = qs.filter(modalidad=filtros["modalidad"])
        for nota in qs:
            comprobante = _tipo_comprobante(nota, tipo)
            estado, estado_display = _estado_consulta(nota)
            if filtros["comprobante"] and filtros["comprobante"] != comprobante:
                continue
            if filtros["estado"] and filtros["estado"] != estado:
                continue
            nota.tipo_nota = tipo
            nota.tipo_comprobante = comprobante
            nota.estado_consulta = estado_display
            nota.es_electronica = comprobante in {"E33", "E34"}
            filas.append(nota)
    filas.sort(key=lambda x: (x.fecha, x.pk), reverse=True)
    return render(request, "comercial/notas/historial.html", {"notas": filas, "filtros": filtros})


@login_required
def notas_historial(request):
    return _historial_notas(request)


@login_required
def notas_lista(request, tipo):
    if tipo not in MODELOS:
        raise PermissionDenied
    return _historial_notas(request, tipo)


@require_http_methods(["GET", "POST"])
@login_required
def nota_crear(request, pk):
    empresa = _empresa(request)
    factura = get_object_or_404(FacturaVenta.objects.prefetch_related("detalles"), pk=pk, empresa=empresa)
    tipo = request.POST.get("tipo", request.GET.get("tipo", "credito")).lower()
    if tipo not in MODELOS or not request.user.has_perm(_permiso(tipo, "add")):
        raise PermissionDenied
    if request.method == "POST":
        lineas=[]
        try:
            for detalle in factura.detalles.all():
                if request.POST.get(f"seleccionar_{detalle.pk}"):
                    lineas.append({"detalle_id": detalle.pk, "cantidad": Decimal(request.POST.get(f"cantidad_{detalle.pk}", "0"))})
            modalidad=request.POST.get("modalidad", "COMERCIAL")
            motivo=request.POST.get("motivo", "").strip()
            context=OperationContext(empresa=empresa,usuario=request.user,request=request,clave_idempotente=request.headers.get("Idempotency-Key", "") or f"nota-ui:{tipo}:{factura.pk}:{request.POST.get('token','')}")
            if factura.ncf.upper().startswith("E"):
                nota=guardar_borrador_electronico(context=context,tipo=tipo.upper(),factura_id=factura.pk,motivo=motivo,modalidad=modalidad,lineas=lineas)
                messages.success(request, f"Borrador electrónico de {tipo} guardado sin efectos fiscales ni financieros.")
                return redirect("comercial:nota_detalle", tipo=tipo, pk=nota.pk)
            servicio=emitir_nota_credito_integrada if tipo == "credito" else emitir_nota_debito_integrada
            resultado=servicio(context=context,factura_id=factura.pk,motivo=motivo,modalidad=modalidad,lineas=lineas)
            nota=_nota(empresa,tipo,resultado["nota_id"])
            _asegurar_pdf_original(nota,empresa,tipo)
            messages.success(request, f"Nota de {tipo} emitida correctamente.")
            return redirect("comercial:nota_detalle", tipo=tipo, pk=nota.pk)
        except (ValidationError, InvalidOperation, ValueError) as exc:
            messages.error(request, "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc))
    return render(request, "comercial/notas/form.html", {"factura": factura, "tipo": tipo, "token": request.POST.get("token") or uuid4().hex, "es_electronica": factura.ncf.upper().startswith("E")})


@require_http_methods(["GET", "POST"])
@login_required
def nota_editar(request,tipo,pk):
    empresa=_empresa(request);nota=_nota(empresa,tipo,pk)
    if nota.estado!="BORRADOR" or nota.ncf or nota.comprobante_id or not request.user.has_perm(_permiso(tipo,"change")):
        raise PermissionDenied
    factura=nota.factura
    if request.method=="POST":
        try:
            lineas=[]
            for detalle in factura.detalles.all():
                if request.POST.get(f"seleccionar_{detalle.pk}"):
                    lineas.append({"detalle_id":detalle.pk,"cantidad":Decimal(request.POST.get(f"cantidad_{detalle.pk}","0"))})
            context=OperationContext(empresa=empresa,usuario=request.user,request=request,clave_idempotente=f"editar-borrador:{tipo}:{nota.pk}")
            nota=guardar_borrador_electronico(context=context,tipo=tipo.upper(),factura_id=factura.pk,nota_id=nota.pk,motivo=request.POST.get("motivo",""),modalidad=request.POST.get("modalidad","COMERCIAL"),lineas=lineas)
            messages.success(request,"Borrador electrónico actualizado.")
            return redirect("comercial:nota_detalle",tipo=tipo,pk=nota.pk)
        except (ValidationError,InvalidOperation,ValueError) as exc:
            messages.error(request,"; ".join(exc.messages) if hasattr(exc,"messages") else str(exc))
    cantidades={d.detalle_factura_id:d.cantidad for d in nota.detalles.all() if d.detalle_factura_id}
    for detalle in factura.detalles.all():detalle.cantidad_borrador=cantidades.get(detalle.pk)
    return render(request,"comercial/notas/form.html",{"factura":factura,"tipo":tipo,"nota":nota,"es_electronica":True,"token":uuid4().hex})


@login_required
def nota_detalle(request, tipo, pk):
    empresa=_empresa(request)
    if not request.user.has_perm(_permiso(tipo)):raise PermissionDenied
    nota=_nota(empresa,tipo,pk)
    filtro={"nota_credito":nota} if tipo=="credito" else {"nota_debito":nota}
    solicitudes=SolicitudAnulacionNotaVenta.objects.filter(empresa=empresa,**filtro).select_related("solicitado_por","autorizado_por","ejecutado_por").order_by("-pk")
    content_type=ContentType.objects.get_for_model(nota)
    historial=EventoAuditoria.objects.filter(empresa=empresa,content_type=content_type,object_id=nota.pk).select_related("usuario")[:50]
    es_electronica=_tipo_comprobante(nota,tipo) in {"E33","E34"}
    return render(request,"comercial/notas/detalle.html",{"nota":nota,"tipo":tipo,"solicitudes_anulacion":solicitudes,"historial":historial,"es_electronica":es_electronica,"puede_editar":nota.estado=="BORRADOR" and not nota.ncf and request.user.has_perm(_permiso(tipo,"change"))})


@require_http_methods(["POST"])
@login_required
def nota_anulacion_solicitar(request,tipo,pk):
    empresa=_empresa(request);tipo_servicio=tipo.upper();nota=_nota(empresa,tipo,pk)
    try:
        solicitud=solicitar_anulacion_nota(context=OperationContext(empresa=empresa,usuario=request.user,request=request,clave_idempotente=request.headers.get("Idempotency-Key","") or request.POST.get("token","")),tipo=tipo_servicio,nota_id=nota.pk,motivo=request.POST.get("motivo",""))
        messages.success(request,f"Solicitud de anulación #{solicitud.pk} registrada.")
    except ValidationError as exc:messages.error(request,"; ".join(exc.messages))
    return redirect("comercial:nota_detalle",tipo=tipo,pk=pk)


@require_http_methods(["POST"])
@login_required
def nota_anulacion_accion(request,pk,accion):
    empresa=_empresa(request);context=OperationContext(empresa=empresa,usuario=request.user,request=request,clave_idempotente=request.headers.get("Idempotency-Key","") or request.POST.get("token",""))
    solicitud=get_object_or_404(SolicitudAnulacionNotaVenta.objects.select_related("nota_credito","nota_debito"),pk=pk,empresa=empresa)
    servicios={"autorizar":lambda:autorizar_anulacion_nota(context=context,solicitud_id=pk),"rechazar":lambda:rechazar_anulacion_nota(context=context,solicitud_id=pk,motivo=request.POST.get("motivo","")),"ejecutar":lambda:ejecutar_anulacion_nota(context=context,solicitud_id=pk)}
    if accion not in servicios:raise PermissionDenied
    try:servicios[accion]();messages.success(request,f"Solicitud de anulación {accion} completada.")
    except ValidationError as exc:messages.error(request,"; ".join(exc.messages))
    return redirect("comercial:nota_detalle",tipo=solicitud.tipo_nota.lower(),pk=solicitud.nota.pk)


def _render_pdf(nota,empresa,tipo,*,borrador=False):
    buffer=BytesIO();doc=SimpleDocTemplate(buffer,pagesize=letter,rightMargin=.55*inch,leftMargin=.55*inch,topMargin=.55*inch,bottomMargin=.55*inch)
    styles=getSampleStyleSheet();story=[];tradicional=nota.ncf.startswith(("B03","B04"))
    if tradicional and not borrador:
        _pdf_gubernamental(story,nota=nota,empresa=empresa,tipo=tipo,styles=styles,gubernamental=nota.modalidad=="GUBERNAMENTAL")
        doc.build(story,onFirstPage=_marco_gubernamental,onLaterPages=_marco_gubernamental)
        return buffer.getvalue()
    encabezado=f"NOTA DE {tipo.upper()}"
    story += [Paragraph(empresa.nombre,styles["Title"]),Paragraph(encabezado,styles["Heading2"])]
    if borrador:
        story += [Paragraph("<b>BORRADOR - SIN VALIDEZ FISCAL</b>",styles["Heading2"]),Paragraph("Esta previsualización no contiene QR, firma digital ni código de seguridad y no representa un e-CF emitido.",styles["Normal"])]
    story.append(Spacer(1,8))
    datos=[["Número",nota.numero],["NCF",nota.ncf or "No aplica"],["NCF modificado",nota.ncf_modificado or "No aplica"],["Factura original",nota.factura.numero],["Fecha",nota.fecha.strftime("%d/%m/%Y")],["Cliente",str(nota.factura.cliente)],["Modalidad",nota.get_modalidad_display()],["Motivo",nota.motivo]]
    tabla=Table(datos,colWidths=[1.45*inch,5.35*inch]);tabla.setStyle(TableStyle([("GRID",(0,0),(-1,-1),.4,colors.grey),("BACKGROUND",(0,0),(0,-1),colors.HexColor("#e8eef7")),("VALIGN",(0,0),(-1,-1),"TOP"),("FONTNAME",(0,0),(0,-1),"Helvetica-Bold"),("PADDING",(0,0),(-1,-1),6)]));story += [tabla,Spacer(1,14)]
    filas=[["Descripción","Cantidad","Precio","Exento","Gravado","ITBIS","Total"]]
    for d in nota.detalles.all():filas.append([d.descripcion,str(d.cantidad),f"{d.precio_unitario:,.2f}",f"{d.subtotal_exento:,.2f}",f"{d.subtotal_gravado:,.2f}",f"{d.impuesto:,.2f}",f"{d.monto:,.2f}"])
    detalle=Table(filas,repeatRows=1,colWidths=[2.25*inch,.65*inch,.85*inch,.8*inch,.8*inch,.7*inch,.85*inch]);detalle.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#183153")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),.35,colors.grey),("ALIGN",(1,1),(-1,-1),"RIGHT"),("FONTSIZE",(0,0),(-1,-1),8),("PADDING",(0,0),(-1,-1),5)]));story += [detalle,Spacer(1,12)]
    totales=[["Subtotal exento",f"{nota.subtotal_exento:,.2f}"],["Subtotal gravado",f"{nota.subtotal_gravado:,.2f}"],["ITBIS",f"{nota.impuesto:,.2f}"],["TOTAL",f"{nota.total:,.2f}"]];t=Table(totales,colWidths=[5.7*inch,1.2*inch]);t.setStyle(TableStyle([("ALIGN",(1,0),(-1,-1),"RIGHT"),("FONTNAME",(0,-1),(-1,-1),"Helvetica-Bold"),("LINEABOVE",(0,-1),(-1,-1),1,colors.black)]));story.append(t)
    doc.build(story);return buffer.getvalue()


@transaction.atomic
def _asegurar_pdf_original(nota,empresa,tipo):
    Modelo=MODELOS[tipo]
    bloqueada=Modelo.objects.select_for_update().get(pk=nota.pk,empresa=empresa)
    if bloqueada.pdf_original:
        with bloqueada.pdf_original.open("rb") as archivo:return archivo.read(),bloqueada
    if bloqueada.estado!="EMITIDA" or bloqueada.ncf.startswith(("E33","E34")):
        raise ValidationError("La nota no dispone de una representación PDF definitiva.")
    contenido=_render_pdf(bloqueada,empresa,tipo)
    nombre=f"{empresa.pk}/{tipo}/{bloqueada.numero}.pdf"
    bloqueada.pdf_original.save(nombre,ContentFile(contenido),save=False)
    bloqueada.pdf_hash=hashlib.sha256(contenido).hexdigest()
    bloqueada.pdf_generado_en=timezone.now()
    bloqueada.pdf_plantilla_version="notas-tradicionales-v1"
    bloqueada.save(update_fields=["pdf_original","pdf_hash","pdf_generado_en","pdf_plantilla_version","actualizado_en"])
    return contenido,bloqueada


def _respuesta_pdf(contenido,nota,*,descargar):
    response=HttpResponse(contenido,content_type="application/pdf")
    disposicion="attachment" if descargar else "inline"
    response["Content-Disposition"]=f'{disposicion}; filename="{nota.numero}.pdf"'
    response["Cache-Control"]="private, no-store"
    return response


@login_required
def nota_pdf(request,tipo,pk,descargar=False):
    empresa=_empresa(request)
    if not request.user.has_perm(_permiso(tipo)):raise PermissionDenied
    nota=_nota(empresa,tipo,pk)
    if _tipo_comprobante(nota,tipo) in {"E33","E34"}:
        return HttpResponse("La representación impresa e-CF no está disponible hasta completar la firma, transmisión y validación fiscal ante la DGII.",status=409,content_type="text/plain; charset=utf-8")
    try:contenido,nota=_asegurar_pdf_original(nota,empresa,tipo)
    except ValidationError as exc:return HttpResponse("; ".join(exc.messages),status=409,content_type="text/plain; charset=utf-8")
    return _respuesta_pdf(contenido,nota,descargar=descargar)


@login_required
def nota_pdf_previsualizar(request,tipo,pk):
    empresa=_empresa(request)
    if not request.user.has_perm(_permiso(tipo)):raise PermissionDenied
    nota=_nota(empresa,tipo,pk)
    if nota.estado!="BORRADOR" or _tipo_comprobante(nota,tipo) not in {"E33","E34"}:raise PermissionDenied
    return _respuesta_pdf(_render_pdf(nota,empresa,tipo,borrador=True),nota,descargar=False)
