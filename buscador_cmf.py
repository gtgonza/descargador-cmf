#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Buscador de entidades de la CMF por nombre.

Baja el listado público de entidades de un registro (vigentes y no vigentes)
desde cmfchile.cl, lo guarda en memoria por 24 horas y permite buscar por
nombre para obtener el RUT:

    >>> buscar("aguas andina", "RVEMI", "V")
    [{'rut': '61808000', 'dv': '...', 'nombre': 'AGUAS ANDINAS S.A.', 'vigente': True}, ...]

La búsqueda ignora mayúsculas, tildes y puntuación, y acepta palabras
incompletas ("aguas andina" encuentra "AGUAS ANDINAS S.A."). Si no hay
coincidencias exactas, tolera errores menores de tipeo.

USO POR LÍNEA DE COMANDOS
-------------------------
    python buscador_cmf.py aguas andinas
"""

from __future__ import annotations

import re
import sys
import threading
import time
import unicodedata
from difflib import SequenceMatcher

import requests
from bs4 import BeautifulSoup

LISTADO_URL = "https://www.cmfchile.cl/institucional/mercados/consulta.php"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Accept-Language": "es-CL,es;q=0.9",
}
VIGENCIA_CACHE_SEG = 24 * 3600

_CACHE: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_CANDADO = threading.Lock()


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y sin puntuación: 'Aguas Andinas S.A.' -> 'aguas andinas s a'."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(c)
    )
    return " ".join(re.sub(r"[^a-z0-9]+", " ", sin_tildes.lower()).split())


def _descargar_listado(tipoentidad: str, mercado: str) -> list[dict]:
    resp = requests.get(
        LISTADO_URL,
        params={"mercado": mercado, "Estado": "TO", "entidad": tipoentidad},
        headers=HEADERS, timeout=40,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    entidades, vistos = [], set()
    for fila in soup.find_all("tr"):
        celdas = [td.get_text(" ", strip=True) for td in fila.find_all("td")]
        if len(celdas) < 2:
            continue
        m = re.fullmatch(r"(\d{6,9})-([0-9kK])", celdas[0].replace(".", ""))
        if not m or m.group(1) in vistos:
            continue
        vistos.add(m.group(1))
        nombre = " ".join(celdas[1].split())
        estado = normalizar(celdas[2]) if len(celdas) > 2 else ""
        entidades.append({
            "rut": m.group(1),
            "dv": m.group(2).upper(),
            "nombre": nombre,
            "vigente": not estado.startswith("no"),
            "_norma": normalizar(nombre),
        })
    if not entidades:
        raise RuntimeError("El listado de la CMF llegó vacío o cambió de formato.")
    return entidades


def listado(tipoentidad: str, mercado: str) -> list[dict]:
    """Listado completo del registro, desde memoria si se bajó hace menos de 24 horas."""
    clave = (tipoentidad, mercado)
    with _CANDADO:
        guardado = _CACHE.get(clave)
        if guardado and time.time() - guardado[0] < VIGENCIA_CACHE_SEG:
            return guardado[1]
        try:
            entidades = _descargar_listado(tipoentidad, mercado)
        except Exception:
            if guardado:  # mejor un listado antiguo que ninguno
                return guardado[1]
            raise
        _CACHE[clave] = (time.time(), entidades)
        return entidades


def _coincide(palabras_consulta: list[str], palabras_nombre: list[str], tolerante: bool) -> bool:
    for pc in palabras_consulta:
        if any(pn.startswith(pc) for pn in palabras_nombre):
            continue
        if tolerante and len(pc) >= 4 and any(
            SequenceMatcher(None, pc, pn[:len(pc) + 1]).ratio() >= 0.8 for pn in palabras_nombre
        ):
            continue
        return False
    return True


def buscar(texto: str, tipoentidad: str = "RVEMI", mercado: str = "V", limite: int = 12) -> list[dict]:
    """Entidades del registro cuyo nombre contiene todas las palabras de `texto`."""
    consulta = normalizar(texto)
    if not consulta:
        return []
    palabras = consulta.split()
    entidades = listado(tipoentidad, mercado)

    hallados = [e for e in entidades if _coincide(palabras, e["_norma"].split(), False)]
    if not hallados:
        hallados = [e for e in entidades if _coincide(palabras, e["_norma"].split(), True)]

    # Primero las vigentes, luego las que comienzan con lo buscado, luego las de nombre más corto.
    hallados.sort(key=lambda e: (not e["vigente"], not e["_norma"].startswith(consulta),
                                 len(e["nombre"]), e["nombre"]))
    return [{k: v for k, v in e.items() if not k.startswith("_")} for e in hallados[:limite]]


if __name__ == "__main__":
    for e in buscar(" ".join(sys.argv[1:]) or "aguas andinas"):
        print(f"{e['rut']}-{e['dv']}  {e['nombre']}  ({'vigente' if e['vigente'] else 'no vigente'})")
