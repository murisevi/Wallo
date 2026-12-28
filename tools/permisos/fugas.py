"""Deteccion de secretos conocidos en la salida de una operacion.

Compara la salida con cada secreto del almacen, tambien cuando el secreto:
- ocupa varias lineas, y solo sale una de ellas;
- sale escapado (JSON dentro de JSON, repr, porcentajes de URL o entidades HTML);
- esta anidado en listas, claves o un documento JSON;
- sale repartido entre varios campos;
- sale en Base64 o en hexadecimal.

Es una segunda barrera contra descuidos de un manejador revisado. No puede reconocer un
secreto cifrado, resumido o transformado de otro modo a proposito.
"""

from __future__ import annotations

import base64
import html
import json
import re
from collections.abc import Iterable, Iterator
from typing import Any
from urllib.parse import unquote

# Un fragmento mas corto coincidiria por casualidad con textos normales.
MIN_LINE_LENGTH = 8
MIN_NESTED_LENGTH = 16
MIN_ENCODED_LENGTH = 12
MIN_SPLIT_LENGTH = 12
MAX_UNESCAPE_ROUNDS = 8

_ESCAPE = re.compile(
    r"\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([nrtbfv0])|(.))", re.DOTALL
)
_WHITESPACE = re.compile(r"\s+")


def _unescape(text: str) -> str:
    """Quita un nivel de escapado."""

    def replace(match: re.Match[str]) -> str:
        code = match[1] or match[2]
        if code:
            return chr(int(code, 16))
        return " " if match[3] else match[4]

    text = unquote(html.unescape(_ESCAPE.sub(replace, text)))
    # Une los pares sustitutos que JSON escribe para los caracteres fuera del BMP.
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _views(text: str) -> set[str]:
    """El texto con cada nivel de escapado, sin espacios ni saltos de linea."""
    views = {_WHITESPACE.sub("", text)}
    for _ in range(MAX_UNESCAPE_ROUNDS):
        plain = _unescape(text)
        if plain == text:
            break
        text = plain
        views.add(_WHITESPACE.sub("", text))
    return views


def _strings(value: Any) -> Iterator[str]:
    """Valores de texto de una estructura JSON, sin las claves."""
    if isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value
    elif value is not None:
        yield json.dumps(value)


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _parts(secret: str) -> Iterator[str]:
    """El secreto y los trozos que ya son sensibles por si solos."""
    yield secret
    for text in (secret, _unescape(secret)):
        lines = text.splitlines()
        if len(lines) > 1:
            for line in lines:
                # Las cabeceras de un PEM no son secretas.
                if not line.startswith("-----") and len(line.strip()) >= MIN_LINE_LENGTH:
                    yield line
    try:
        document = json.loads(secret)
    except (ValueError, RecursionError):
        return
    if isinstance(document, (dict, list)):
        for text in _strings(document):
            if len(text) >= MIN_NESTED_LENGTH:
                yield from _parts(text)


def _base64_needles(raw: bytes) -> Iterator[str]:
    """El Base64 cambia segun la posicion del secreto: hay tres alineaciones."""
    for offset in range(3):
        encoded = base64.b64encode(b"\0" * offset + raw).decode("ascii")
        # Solo los caracteres que dependen del secreto y de nada mas.
        yield encoded[(offset * 8 + 5) // 6 : (offset + len(raw)) * 8 // 6]


class SecretScanner:
    def __init__(self, secrets: Iterable[str]) -> None:
        self._plain: set[str] = set()
        self._base64: set[str] = set()
        self._hex: set[str] = set()
        for secret in secrets:
            for part in _parts(secret):
                self._plain |= _views(part)
                raw = part.strip().encode("utf-8", "surrogatepass")
                self._base64 |= {
                    needle
                    for needle in _base64_needles(raw)
                    if len(needle) >= MIN_ENCODED_LENGTH
                }
                if len(raw) * 2 >= MIN_ENCODED_LENGTH:
                    self._hex.add(raw.hex())
        self._plain.discard("")
        self._splittable = {n for n in self._plain if len(n) >= MIN_SPLIT_LENGTH}

    def found_in(self, value: Any) -> bool:
        """`value` es una estructura JSON ya normalizada."""
        strings, keys = list(_strings(value)), list(_keys(value))
        # Con separador, cada texto se busca entero. Sin el, aparecen los secretos
        # repartidos entre varios campos.
        if any(self._matches(view, self._plain) for view in _views("\0".join(strings + keys))):
            return True
        return any(
            any(needle in view for needle in self._splittable)
            for texts in (strings, keys)
            for view in _views("".join(texts))
        )

    def _matches(self, view: str, plain: set[str]) -> bool:
        if any(needle in view for needle in plain):
            return True
        standard = view.replace("-", "+").replace("_", "/")
        if any(needle in standard for needle in self._base64):
            return True
        lowered = view.lower()
        return any(needle in lowered for needle in self._hex)
