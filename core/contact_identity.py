"""Identidad de clientes/proveedores y consulta de una fuente configurada.

Este módulo no representa una conexión oficial con DGII.  El proveedor por
defecto usa exclusivamente un catálogo configurado por el operador y declara
su procedencia en cada respuesta.
"""

from __future__ import annotations

import re
import json
import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.utils import timezone
from django.utils.module_loading import import_string


TIPOS_IDENTIFICACION = (
    ("", "Seleccione el tipo"),
    ("RNC", "RNC"),
    ("CEDULA", "Cédula"),
    ("OTRO", "Otra identificación"),
)
_TIPOS = {value for value, _label in TIPOS_IDENTIFICACION if value}
_FORMATO_PERMITIDO = re.compile(r"^[A-Za-z0-9 -]+$")
logger = logging.getLogger(__name__)


class FuenteIdentidadNoDisponible(RuntimeError):
    pass


class TiempoConsultaIdentidadAgotado(TimeoutError):
    pass


def normalizar_identificacion(valor: str | None) -> str:
    """Retira solo espacios y guiones; cualquier otro símbolo es inválido."""
    texto = (valor or "").strip()
    if not texto:
        return ""
    if not _FORMATO_PERMITIDO.fullmatch(texto):
        raise ValidationError(
            "La identificación contiene caracteres no permitidos; use letras, números, espacios o guiones."
        )
    return re.sub(r"[ -]", "", texto).upper()


def inferir_tipo_identificacion(valor_normalizado: str) -> str:
    if valor_normalizado.isdigit() and len(valor_normalizado) == 9:
        return "RNC"
    if valor_normalizado.isdigit() and len(valor_normalizado) == 11:
        return "CEDULA"
    return "OTRO"


def validar_identificacion(valor: str | None, tipo: str | None) -> str:
    tipo = (tipo or "").strip().upper()
    if tipo not in _TIPOS:
        raise ValidationError("Seleccione el tipo de identificación.")
    normalizada = normalizar_identificacion(valor)
    if not normalizada:
        raise ValidationError("Escriba una identificación para consultar.")
    if tipo == "RNC" and (not normalizada.isdigit() or len(normalizada) != 9):
        raise ValidationError("El formato RNC aceptado contiene exactamente 9 dígitos.")
    if tipo == "CEDULA" and (not normalizada.isdigit() or len(normalizada) != 11):
        raise ValidationError("El formato de cédula aceptado contiene exactamente 11 dígitos.")
    if tipo == "OTRO" and inferir_tipo_identificacion(normalizada) != "OTRO":
        raise ValidationError("Seleccione RNC o cédula para una identificación numérica de 9 u 11 dígitos.")
    if tipo == "OTRO" and not 4 <= len(normalizada) <= 40:
        raise ValidationError("La otra identificación debe contener entre 4 y 40 caracteres.")
    return normalizada


@dataclass(frozen=True)
class ResultadoFuenteIdentidad:
    encontrado: bool
    datos: dict[str, Any]
    procedencia: str
    actualizado_en: str | None = None


def proveedor_catalogo_local(*, identificacion: str, tipo: str, timeout: float) -> ResultadoFuenteIdentidad:
    del timeout  # La fuente es local; se conserva una interfaz uniforme.
    if not hasattr(settings, "CONTACT_IDENTITY_CATALOG"):
        raise FuenteIdentidadNoDisponible("No existe una fuente de identificación configurada.")
    catalogo = settings.CONTACT_IDENTITY_CATALOG
    if not isinstance(catalogo, dict):
        raise FuenteIdentidadNoDisponible("La fuente configurada no tiene un formato utilizable.")
    registro = catalogo.get(f"{tipo}:{identificacion}") or catalogo.get(identificacion)
    procedencia = getattr(settings, "CONTACT_IDENTITY_SOURCE_NAME", "Catálogo local configurado")
    actualizado = getattr(settings, "CONTACT_IDENTITY_SOURCE_UPDATED_AT", None)
    if registro is None:
        return ResultadoFuenteIdentidad(False, {}, procedencia, actualizado)
    if not isinstance(registro, dict):
        raise FuenteIdentidadNoDisponible("El registro configurado no tiene un formato utilizable.")
    return ResultadoFuenteIdentidad(True, dict(registro), procedencia, actualizado)


def consultar_identificacion(*, identificacion: str, tipo: str) -> dict[str, Any]:
    normalizada = validar_identificacion(identificacion, tipo)
    tipo = tipo.upper()
    provider = getattr(
        settings,
        "CONTACT_IDENTITY_PROVIDER",
        "core.contact_identity.proveedor_catalogo_local",
    )
    if isinstance(provider, str):
        provider = import_string(provider)
    timeout = float(getattr(settings, "CONTACT_IDENTITY_TIMEOUT_SECONDS", 5))
    resultado = provider(identificacion=normalizada, tipo=tipo, timeout=timeout)
    if not isinstance(resultado, ResultadoFuenteIdentidad):
        raise FuenteIdentidadNoDisponible("El proveedor devolvió una respuesta incompatible.")

    campos_admitidos = {
        "razon_social", "nombre_comercial", "actividad_economica", "telefono",
        "correo", "direccion_fiscal", "provincia", "municipio", "pais", "sitio_web",
        "estado_fiscal",
    }
    datos = {key: value for key, value in resultado.datos.items() if key in campos_admitidos and value not in (None, "")}
    return {
        "estado": "encontrado" if resultado.encontrado else "no_encontrado",
        "formato_valido": True,
        "identificacion": normalizada,
        "tipo": tipo,
        "datos": datos if resultado.encontrado else {},
        "procedencia": resultado.procedencia,
        "consultado_en": timezone.now().isoformat(),
        "fuente_actualizada_en": resultado.actualizado_en,
        "verificacion_oficial": False,
    }


def responder_consulta_identificacion(request, *, empresa) -> JsonResponse:
    """Respuesta HTTP común; no persiste contactos ni resultados."""
    try:
        payload = json.loads(request.body or b"{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"estado": "error", "mensaje": "La solicitud no contiene JSON válido."}, status=400)
    try:
        resultado = consultar_identificacion(
            identificacion=payload.get("identificacion", ""),
            tipo=payload.get("tipo", ""),
        )
    except ValidationError as exc:
        return JsonResponse({
            "estado": "invalido", "formato_valido": False,
            "mensaje": "; ".join(exc.messages),
        }, status=400)
    except (TiempoConsultaIdentidadAgotado, TimeoutError):
        return JsonResponse({
            "estado": "timeout",
            "mensaje": "La fuente no respondió dentro del tiempo permitido. Esto no significa que la identificación no exista.",
        }, status=504)
    except (FuenteIdentidadNoDisponible, ConnectionError):
        return JsonResponse({
            "estado": "no_disponible",
            "mensaje": "La fuente de consulta no está disponible. Puede continuar el alta manual según las reglas vigentes.",
        }, status=503)
    except Exception:
        logger.exception("Fallo controlado en consulta de identificación")
        return JsonResponse({
            "estado": "error", "mensaje": "No fue posible completar la consulta. Los datos escritos se conservaron."
        }, status=502)
    status = 200 if resultado["estado"] == "encontrado" else 404
    resultado["empresa_id"] = empresa.pk
    if status == 404:
        resultado["mensaje"] = "No se encontró una coincidencia en la fuente indicada."
    return JsonResponse(resultado, status=status)
