"""Textos entregados, sin los ejemplos ni instrucciones para quien prepara el documento."""
import json
import re
from pathlib import Path

from django.core.exceptions import ValidationError

CATALOGO = json.loads(Path(__file__).with_name("textos_gh.json").read_text(encoding="utf-8"))
CONTRATOS = CATALOGO["contratos"]
CARTAS = CATALOGO["cartas"]
TITULOS = CATALOGO["titulos"]
VARIABLE = re.compile(r"{{\s*([a-z_0-9]+)\s*}}")
VERSION = "GH-RD-2026-12-31-V1"
EN_PREPARACION = {
    "SERVICIOS": "Falta historial salarial de cierre y devengado certificado por período.",
    "ADENDA": "Requiere original firmado, condiciones aprobadas y soporte de representación.",
}
CAUSAS = {
    "SERVICIO": "la naturaleza necesariamente limitada del servicio",
    "SUSTITUCION": "la sustitución provisional de una persona durante su ausencia",
    "INTERES": "una condición que responde al interés acreditado de la persona trabajadora",
}

# Campos complementarios. No exponer como controles editables valores maestros o calculados.
CAMPOS = {
    "empresa_tipo_juridico": "Tipo jurídico",
    "empresa_pais_constitucion": "País de constitución",
    "representante_nacionalidad": "Nacionalidad del representante",
    "representante_edad": "Edad del representante al firmar",
    "representante_sexo": "Sexo del representante",
    "representante_estado_civil": "Estado civil del representante",
    "representante_tipo_identificacion": "Tipo de identificación del representante",
    "representante_identificacion": "Identificación del representante",
    "representante_domicilio": "Domicilio del representante",
    "representante_residencia": "Residencia del representante",
    "representante_fundamento_facultades": "Referencia que acredita las facultades del representante",
    "empleado_tipo_identificacion": "Tipo de identificación de la persona trabajadora",
    "empleado_domicilio": "Domicilio de la persona trabajadora",
    "empleado_residencia": "Residencia de la persona trabajadora",
    "supervision_cargo": "Puesto de supervisión verificado",
    "anexo_funciones_referencia": "Referencia del anexo de funciones",
    "referencia_antiguedad_acordada": "Tratamiento documentado de antigüedad previa",
    "ciudad_centro_trabajo": "Ciudad del lugar de trabajo",
    "desplazamientos_condiciones": "Desplazamientos y condiciones",
    "pausa_jornada": "Pausa dentro de la jornada",
    "descanso_semanal": "Descanso semanal",
    "calendario_pago_referencia": "Calendario de pago acordado",
    "regla_pago_q1": "Regla de la primera quincena",
    "regla_pago_q2": "Regla de la segunda quincena",
    "lugar_pago": "Lugar de pago",
    "otros_conceptos_pactados": "Otros conceptos efectivamente pactados",
    "politicas_entregadas_referencia": "Políticas entregadas y referencia",
    "ciudad_firma": "Ciudad de firma",
    "fecha_firma": "Fecha de firma prevista",
    "causa_temporal_categoria": "Supuesto revisado del artículo 33",
    "causa_temporal_soporte": "Respaldo: documento, referencia y fecha",
    "datos_sustitucion": "Sustitución: persona y puesto (si corresponde)",
    "parte_huellas": "Formalidad de firma",
    "testigo_uno": "Primer testigo · nombre e identificación",
    "testigo_dos": "Segundo testigo · nombre e identificación",
    "tipo_documento_identidad": "Tipo de identificación",
}
CAMPOS_ORIGEN = {
    "puesto": "Puesto del contrato", "funciones_principales": "Objeto del contrato",
    "centro_trabajo": "Lugar pactado", "direccion_centro_trabajo": "Dirección del centro",
    "horario_detallado": "Jornada", "anexos_contrato": "Anexos pactados",
    "causa_temporal_descripcion": "Hechos concretos de la causa temporal",
}
OPCIONES_FIRMA = [
    ("", "Seleccione cómo firmarán las partes"),
    ("FIRMAS", "Ambas partes pueden firmar"),
    ("EMPRESA", "Huella del representante"),
    ("EMPLEADO", "Huella del trabajador"),
    ("AMBOS", "Huellas de ambas partes"),
]


CAMPOS.update({
    "empleado_nacionalidad": "Nacionalidad del trabajador",
    "empleado_sexo": "Sexo registrado",
    "empleado_estado_civil": "Estado civil del trabajador",
    "empleado_identificacion": "Núm. de identificación",
    "departamento": "Área vigente",
    "medio_pago": "Medio de pago registrado",
})


def tipo_contrato(tipo):
    """La opción documental no cambia la modalidad registrada."""
    import unicodedata
    t = " ".join(unicodedata.normalize("NFKD", tipo).encode("ascii", "ignore")
                 .decode().upper().replace("_", " ").split())
    if t in {"FIJO", "INDEFINIDO", "TIEMPO INDEFINIDO", "POR TIEMPO INDEFINIDO",
             "INDETERMINADO", "PERMANENTE"}:
        return "CONTRATO"
    if t in {"TEMPORAL", "DETERMINADO", "PLAZO FIJO", "TIEMPO DETERMINADO",
             "POR TIEMPO DETERMINADO", "CIERTO TIEMPO", "POR CIERTO TIEMPO"}:
        return "TEMPORAL"
    return None


def hecho_concreto(texto):
    plano = " ".join(re.findall(r"\w+", (texto or "").casefold()))
    return len(plano) > 11 and plano not in {
        "necesidad temporal", "necesidad transitoria", "por necesidad temporal",
        "causa temporal", "tiempo determinado", "contrato temporal", "no corresponde",
        "por cierto tiempo", "servicio temporal", "necesidades de la empresa",
    }


def variables(tipo):
    source = "\n".join(CONTRATOS[tipo]) if tipo in CONTRATOS else CARTAS[tipo]
    return set(VARIABLE.findall(source))


def complementos(tipo):
    keys = variables(tipo)
    if tipo in CONTRATOS:
        keys.difference_update({"empleado_identificacion", "departamento"})
        keys.update(("parte_huellas", "testigo_uno", "testigo_dos"))
    return {k: v for k, v in CAMPOS.items() if k in keys}


def resolver(texto, datos):
    """Sustitución plana, nunca evaluar Django, HTML ni variables recursivas."""
    def insertar(match):
        campo = match[1]
        if campo not in datos:
            raise ValidationError(f"Variable no admitida: {campo}. Revise la plantilla.")
        return str(datos[campo])
    salida = VARIABLE.sub(insertar, texto)
    if re.search(r"{{|}}|{%|%}|\$\{|\[\[|\]\]", salida):
        raise ValidationError("Hay marcadores sin resolver. Revise los datos y el texto.")
    return salida
