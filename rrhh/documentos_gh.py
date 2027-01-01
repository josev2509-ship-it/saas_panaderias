"""Composición sin escrituras y validación común para HTML, PDF y emisión."""
import hashlib
import json
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

from nomina.models import PlantillaDocumentoRRHH
from .catalogo_gh import (CARTAS, CAMPOS, CAMPOS_ORIGEN, CONTRATOS, TITULOS,
                          VERSION, OPCIONES_FIRMA, resolver, variables)
from .contenido_gh import datos_calculo, datos_carta, datos_contrato, fecha, presente
from .models import ConfiguracionDocumentalGH, Empleado, SolicitudDocumentoRRHH, SalidaEmpleado
from .pdf_gh import recurso_logo


def sello(datos):
    normal = json.dumps(datos, cls=DjangoJSONEncoder, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(normal.encode()).hexdigest()


def identidad(e):
    return f"{e.nombres.strip()} {e.apellidos.strip()}".strip()


def relacion(empresa, solicitud):
    emp = solicitud.empleado
    if empresa.pk != solicitud.empresa_id or emp.empresa_id != empresa.pk:
        raise PermissionDenied
    relacionados = [emp.puesto, emp.departamento, emp.centro, solicitud.entidad_financiera, solicitud.contrato]
    if emp.supervisor_id:
        relacionados.extend([emp.supervisor, emp.supervisor.puesto])
    if any(obj and obj.empresa_id != empresa.pk for obj in relacionados):
        raise PermissionDenied
    if solicitud.contrato_id and (
        solicitud.contrato.empleado_id != emp.pk or solicitud.tipo not in CONTRATOS
    ):
        raise PermissionDenied
    if solicitud.entidad_financiera_id and solicitud.tipo != "BANCARIA":
        raise PermissionDenied


def resolver_firma(empresa, contrato, errores):
    if contrato:
        nombre = (empresa.firmante_predeterminado or "").strip()
        cargo = (empresa.cargo_firmante_predeterminado or "").strip()
        if not presente(nombre) or not presente(cargo):
            errores.append("Mi empresa → firma institucional: complete el representante y su cargo.")
        return {"nombre": nombre, "cargo": cargo, "origen": "EMPRESA", "id": empresa.pk}
    cfg = ConfiguracionDocumentalGH.objects.filter(empresa=empresa).select_related("encargado").first()
    persona = cfg.encargado if cfg else None
    if not persona or persona.empresa_id != empresa.pk or persona.estado != "ACTIVO" or (
        persona.fecha_ingreso > timezone.localdate() or not presente(persona.nombres)
        or not presente(persona.apellidos) or not presente(cfg.cargo)
    ):
        errores.append("Gestión Humana → Configuración → Firma documental: designe un encargado activo y su cargo.")
        return {}
    return {"nombre": identidad(persona), "cargo": cfg.cargo.strip(), "origen": "GH", "id": persona.pk}


def membrete(empresa, errores):
    contacto = {key: (getattr(empresa, key) or "").strip()
                for key in ("nombre", "rnc", "direccion", "ciudad", "correo", "telefono")}
    for k, v in contacto.items():
        if not presente(v):
            errores.append("Mi empresa → complete " + k.replace("rnc", "RNC") + ".")
    if contacto["correo"]:
        from django.core.validators import validate_email
        try:
            validate_email(contacto["correo"])
        except ValidationError:
            errores.append("Mi empresa → revise el correo de contacto.")
    logo = recurso_logo(empresa)
    if not logo:
        errores.append("Mi empresa → falta el logo o no es posible leerlo; verifique el recurso.")
    return contacto, logo


def formalidad(datos, errores):
    modo = datos.get("parte_huellas")
    if modo == "FIRMAS":
        return ""
    if modo not in dict(OPCIONES_FIRMA) or not modo:
        errores.append("Confirme la formalidad de firma aplicable.")
        return ""
    uno, dos = (datos.get(k, "").strip() for k in ("testigo_uno", "testigo_dos"))
    if not all(presente(x) and re.search(r"\d", x) and re.search(r"[^\W\d_]", x)
               for x in (uno, dos)) or re.sub(r"\D", "", uno) == re.sub(r"\D", "", dos):
        errores.append("Para huellas indique dos testigos distintos con nombres e identificaciones.")
        return ""
    return (f"{dict(OPCIONES_FIRMA)[modo]}. Los dos testigos que suscriben certifican que el acto "
            "se leyó a las partes y estas expresaron su aprobación. Se requiere la intervención "
            "presencial y la impresión de las huellas correspondientes. Artículo 21.")


def contenido_base(tipo, datos, firmas):
    if tipo in CONTRATOS:
        titulo, partes, empresa, trabajador, *clausulas = CONTRATOS[tipo]
        bloques = [("titulo", partes), ("texto", empresa), ("texto", trabajador)]
        for titulo_cl, parrafo in zip(clausulas[::2], clausulas[1::2], strict=True):
            bloques.extend([("titulo", titulo_cl), ("texto", parrafo)])
        bloques.extend(firmas)
        return titulo, bloques
    partes = CARTAS[tipo].split("\n\n")
    if tipo == "CAPACITACION" and datos.get("fecha_inicio_capacitacion") == datos.get("fecha_fin_capacitacion"):
        partes[3] = ("La actividad se desarrolló el {{fecha_inicio_capacitacion}}, según los registros "
                        "de participación verificados por Gestión Humana para esta emisión.")
    return partes[0].removeprefix("Asunto: "), [("texto", x) for x in partes[1:]]


def personalizar(tipo, bloques, valores, errores):
    plantilla = PlantillaDocumentoRRHH.objects.filter(empresa_id=valores["empresa_id"], tipo=tipo, activo=True).first()
    if not plantilla:
        return bloques, "", None
    # El cuerpo oficial y los firmantes son obligatorios. Las personalizaciones
    # solo añaden texto revisado, no sustituyen cláusulas ni la política de firma.
    cabecera = plantilla.encabezado.strip()
    extra = plantilla.cuerpo.strip()
    pie = plantilla.pie.strip()
    if len(pie) > 320 or len(cabecera) > 1200 or len(extra) > 12000:
        errores.append("Revise la longitud de la plantilla: encabezado 1200, complemento 12000 y pie 320.")
        return bloques, "", None
    ref = {"id": plantilla.pk, "huella": sello([cabecera, extra, pie])}
    if cabecera:
        bloques = [("aviso", cabecera), *bloques]
    if extra:
        bloques.extend([("titulo", "Información complementaria verificada"), ("texto", extra)])
    return bloques, pie, ref


def componer(s, empresa, *, logo_y_contacto=None):
    """Una composición canónica. Un dato desconocido nunca habilita la firma."""
    relacion(empresa, s)
    tipo, e = s.tipo, s.empleado
    es_contrato = tipo in CONTRATOS
    hoy = timezone.localdate()
    errores = []
    cab, logo = logo_y_contacto or membrete(empresa, errores)
    firma = resolver_firma(empresa, es_contrato, errores)
    extra = s.preparacion.get("datos", {})
    nombre = identidad(e)
    v = dict(
        empresa_nombre=cab["nombre"], nombre_empresa=cab["nombre"], empresa_id=empresa.pk,
        empresa_rnc=cab["rnc"], rnc_empresa=cab["rnc"], empresa_direccion=cab["direccion"],
        empresa_ciudad=cab["ciudad"], empresa_correo=cab["correo"], empresa_telefono=cab["telefono"],
        ciudad_emision=cab["ciudad"], fecha_emision=fecha(hoy), empleado_nombre=nombre,
        empleado=nombre, empresa=cab["nombre"], puesto=e.puesto.nombre, departamento=e.departamento.nombre,
        codigo_empleado=e.codigo,
        fecha_ingreso=fecha(e.fecha_ingreso), empleado_identificacion=e.identificacion,
        representante_nombre=firma.get("nombre", ""), representante_cargo=firma.get("cargo", ""),
        nombre_encargado_gh=firma.get("nombre", ""), cargo_encargado_gh=firma.get("cargo", ""),
    )
    if not e.nombres.strip() or not e.apellidos.strip() or not e.codigo.strip():
        errores.append("Complete el nombre, apellido y código del expediente.")
    formal = []
    firmas = []
    origen = {}
    if es_contrato:
        v.update(datos_contrato(s, extra, hoy, errores))
        texto = formalidad(extra, errores)
        if texto:
            formal.append(("texto", texto))
        if s.contrato_id:
            c = s.contrato
            origen = {"id": c.pk, "numero": c.numero, "version": c.version, "modalidad": c.tipo,
                      "inicio": c.inicio, "fin": c.fin, "salario": str(c.salario), "estado": c.estado}
            if c.renovacion_de_id and (c.renovacion_de.empresa_id != empresa.pk or c.renovacion_de.empleado_id != e.pk):
                raise PermissionDenied
        if s.tipo == "TEMPORAL" and not s.preparacion.get("revision_por"):
            errores.append("Falta la revisión del supuesto temporal por un responsable autorizado de Contratos.")
        if v.get("parte_huellas") != "FIRMAS" and texto:
            firmas.extend(["Testigo 1 · " + extra["testigo_uno"], "Testigo 2 · " + extra["testigo_dos"]])
    else:
        v.update(datos_carta(s, extra, hoy, errores))
        if tipo in {"REGALIA", "LIQUIDACION"}:
            if not s.preparacion.get("regalia" if tipo == "REGALIA" else "liquidacion"):
                errores.append("Vincule un cálculo verificable del expediente.")
            else:
                v.update(datos_calculo(s, hoy, errores))
        if tipo == "CAPACITACION" and not s.preparacion.get("curso"):
            errores.append("Seleccione asistencia verificada de esta persona.")
        if tipo in {"BANCARIA", "CONSULAR"} and not presente(s.proposito):
            errores.append("Indique la finalidad confirmada de la carta.")
        if tipo == "CONSULAR" and not all(presente(x) for x in (s.destinatario, s.pais_destino)):
            errores.append("Indique la misión consular y el país de destino verificados.")
    if not s.preparacion.get("confirmado"):
        errores.append("Coteje los datos y condiciones antes de emitir.")
    if es_contrato:
        if e.forma_pago in ("TRANSFERENCIA", "CHEQUE", "EFECTIVO"):
            v["medio_pago"] = e.forma_pago.title()
        if not v.get("empleado_edad") or v["empleado_edad"] < 18:
            errores.append("El modelo para personas adultas requiere fecha de nacimiento acreditada y mayoría de edad.")
        if extra.get("representante_edad", "0").isdigit() and int(extra.get("representante_edad", "0")) < 18:
            errores.append("Confirme la mayoría de edad y las facultades del representante.")
        if not e.sexo.strip() or not e.estado_civil.strip() or not e.nacionalidad.strip():
            errores.append("Complete nacionalidad, sexo y estado civil en la ficha del empleado.")
    if not es_contrato and tipo not in ("EXPEDIENTE", "REGALIA", "LIQUIDACION"):
        v["nombre_completo_colaborador"] = nombre
    if not v.get("empleado_edad") and es_contrato:
        errores.append("Complete la fecha de nacimiento válida en el expediente.")
    datos = {k: str(t).strip() if t is not None else "" for k, t in v.items()}
    for clave in sorted(variables(tipo)):
        if not presente(datos.get(clave)) or not datos[clave].strip():
            etiqueta = CAMPOS.get(clave) or CAMPOS_ORIGEN.get(clave) or clave.replace("_", " ").capitalize()
            errores.append("Complete o compruebe: " + etiqueta + ".")
            datos[clave] = "«Dato pendiente»"
    titulo, bloques = contenido_base(tipo, datos, formal)
    if s.proposito.strip() and tipo in {"CONSULAR", "BANCARIA", "LABORAL"}:
        bloques.insert(2, ("texto", "Finalidad solicitada: " + s.proposito.strip()))
    bloques, pie, plantilla = personalizar(tipo, bloques, datos, errores)
    if es_contrato:
        h = extra.get("parte_huellas")
        firmas[:0] = [
            ("Huella" if h in ("EMPRESA", "AMBOS") else "Firma") + " · Por la empresa\n"
            + firma.get("nombre", "") + " · " + firma.get("cargo", "") + "\n" + cab["nombre"],
            ("Huella" if h in ("EMPLEADO", "AMBOS") else "Firma") + " · La persona trabajadora\n"
            + nombre + " · " + datos.get("empleado_tipo_identificacion", "") + " " + e.identificacion,
        ]
        bloques.append(("titulo", "Firmas pendientes"))
    elif firma:
        firmas = ["Atentamente,\n" + firma["nombre"] + "\n" + firma["cargo"] + "\n" + cab["nombre"]]
    if not s.numero or not s.version:
        errores.append("Falta la referencia y versión de la solicitud.")
    resultado = dict(
        esquema=1, modelo=VERSION, tipo=tipo, numero=s.numero, version=s.version, membrete=cab,
        logo=logo, fecha=hoy, lugar_fecha=cab["ciudad"] + " · " + fecha(hoy),
        empleado={"id": e.pk, "codigo": e.codigo, "nombre": nombre},
        contrato=origen, firmante=firma, plantilla=plantilla,
        destino={"banco": s.entidad_financiera_id, "mision": s.destinatario,
                 "pais": s.pais_destino, "proposito": s.proposito},
        preparacion=s.preparacion, firmas=firmas, empresa_id=empresa.pk,
        contrato_ref=(f"{origen['numero']} · v{origen['version']}" if origen else ""),
    )
    try:
        resultado.update(
            titulo=resolver(titulo, datos), pie=resolver(pie, datos),
            bloques=[(est, resolver(p, datos)) for est, p in bloques],
        )
        for etiqueta in [*cab.values(), *firmas, s.numero, resultado["contrato_ref"]]:
            resolver(etiqueta, {})
        if any("«Dato pendiente»" in str(x) for x in resultado.values()):
            errores.append("La vista previa aún contiene datos pendientes.")
    except ValidationError as ex:
        errores.extend(ex.messages)
        resultado.update(titulo=s.get_tipo_display(), bloques=[], pie="")
    resultado["alertas"] = list(dict.fromkeys(errores))
    return json.loads(json.dumps(resultado, cls=DjangoJSONEncoder, ensure_ascii=False))
