"""PDF institucional de GH. Sin escritura en disco ni cambios a otros informes."""
import base64
from hashlib import sha256
from io import BytesIO
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from PIL import Image, ImageOps
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer


def recurso_logo(empresa):
    if not empresa.logo:
        return None
    try:
        with empresa.logo.storage.open(empresa.logo.name, "rb") as f:
            original = f.read(8388609)
        if len(original) > 8388608:
            return None
        with Image.open(BytesIO(original)) as imagen:
            if imagen.width * imagen.height > 18000000:
                return None
            logo = ImageOps.exif_transpose(imagen).convert("RGBA")
            logo.thumbnail((660, 352), Image.Resampling.LANCZOS)
            buf = BytesIO()
            logo.save(buf, "PNG")
        return {"archivo": empresa.logo.name, "sha256": sha256(original).hexdigest(),
                "imagen": base64.b64encode(buf.getvalue()).decode("ascii")}
    except (ValueError, OSError, Image.DecompressionBombError):
        return None


def _texto(valor):
    return escape(str(valor)).replace("\n", "<br/>")


def _canvas(*args, **kw):
    kw["invariant"] = 1
    return canvas.Canvas(*args, **kw)


@lru_cache(maxsize=1)
def _tipografia():
    # ReportLab incluye ambas fuentes. No utilizar rutas globales ni recursos remotos.
    import reportlab
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    fuentes = Path(reportlab.__file__).parent / "fonts"
    for nombre, archivo in (("GHTexto", "Vera.ttf"), ("GHNegrita", "VeraBd.ttf")):
        pdfmetrics.registerFont(TTFont(nombre, str(fuentes / archivo)))


def pdf_gh(ctx, *, borrador=False):
    _tipografia()
    ancho, alto = letter
    margen = 16 * mm
    util = ancho - 2 * margen
    azul = HexColor("#174b80")
    cab = ctx["membrete"]
    archivo = BytesIO()
    imagen = ImageReader(BytesIO(base64.b64decode(ctx["logo"]["imagen"]))) if ctx.get("logo") else None
    cuerpo = ParagraphStyle("Cuerpo", fontName="GHTexto", fontSize=9.8, leading=13.7,
                            spaceAfter=7.5, textColor=HexColor("#132941"), splitLongWords=1, allowOrphans=0)
    rotulo = ParagraphStyle("Sección", parent=cuerpo, fontName="GHNegrita",
                            textColor=azul, spaceBefore=6, spaceAfter=4, keepWithNext=True)
    centro = ParagraphStyle("Razón", parent=rotulo, alignment=1, fontSize=12, leading=14)
    contacto = ParagraphStyle("Contacto", parent=cuerpo, fontSize=9, leading=11.2, alignment=1)
    nota = ParagraphStyle("Nota", parent=cuerpo, fontSize=9, leading=11, textColor=azul)
    head = [Paragraph(_texto(cab["nombre"]), centro),
            Paragraph(_texto(cab["direccion"] + " · " + cab["ciudad"]), contacto),
            Paragraph(_texto("RNC " + cab["rnc"] + "   |   Tel. " + cab["telefono"]
                             + "   |   " + cab["correo"]), contacto)]
    medidas = [p.wrap(util, alto)[1] for p in head]
    if imagen:
        iw, ih = imagen.getSize()
        escala = min(45 * mm / iw, 24 * mm / ih)
        iw, ih = iw * escala, ih * escala
    else:
        ih = 0
    linea = alto - 12 * mm - ih - sum(medidas) - 14
    pie = Paragraph(_texto(ctx.get("pie", "")), nota)
    alto_pie = pie.wrap(util, alto)[1] if ctx.get("pie") else 0
    inferior = 19 * mm + alto_pie
    if linea - inferior < 125 * mm:
        raise ValidationError("Reduzca el texto del pie o revise el membrete.")

    def pagina(c, doc):
        c.saveState()
        y = alto - 12 * mm
        if imagen:
            c.drawImage(imagen, (ancho - iw) / 2, y - ih, iw, ih, mask="auto")
            y -= ih + 5
        for p, h in zip(head, medidas):
            y -= h
            p.drawOn(c, margen, y)
        c.setStrokeColor(azul)
        c.setLineWidth(1.2)
        c.line(margen, linea, ancho - margen, linea)
        if alto_pie:
            pie.drawOn(c, margen, 16 * mm)
        c.setFont("GHTexto", 8.5)
        c.setFillColor(azul)
        c.drawString(margen, 11*mm, ctx["numero"] + "   /   v." + str(ctx["version"]))
        c.drawRightString(ancho-margen, 11*mm, f"Página {doc.page}")
        if borrador:
            c.setFillColor(HexColor("#932e24"))
            c.setFont("GHNegrita", 10)
            c.drawCentredString(ancho/2, alto-8*mm, "BORRADOR — NO EMITIBLE")
        c.restoreState()

    frame = Frame(margen, inferior, util, linea-12-inferior, leftPadding=0,
                  bottomPadding=0, rightPadding=0, topPadding=0)
    doc = BaseDocTemplate(archivo, pagesize=letter, pageTemplates=[PageTemplate("GH", [frame], onPage=pagina)],
                          title=ctx["titulo"], author="SASTRE · Gestión Humana", pageCompression=1)
    principal = ParagraphStyle("Documento", parent=centro, fontSize=14, leading=17, spaceAfter=11)
    historia = [Paragraph(_texto(ctx["lugar_fecha"]), ParagraphStyle("Fecha", parent=nota, alignment=2)),
                Paragraph(_texto(ctx["titulo"]), principal)]
    if ctx.get("alertas"):
        historia.append(Paragraph(_texto("Pendiente: " + " · ".join(ctx["alertas"])), nota))
    estilos = {"titulo": rotulo, "aviso": nota}
    for estilo, texto in ctx["bloques"]:
        if texto:
            historia.append(Paragraph(_texto(texto), estilos.get(estilo, cuerpo)))
    if ctx.get("firmas"):
        for firma in ctx["firmas"]:
            p = Paragraph("______________________________________<br/>" + _texto(firma), cuerpo)
            historia.append(KeepTogether([Spacer(1, 10*mm), p]))
    doc.build(historia, canvasmaker=_canvas)
    return archivo.getvalue()
