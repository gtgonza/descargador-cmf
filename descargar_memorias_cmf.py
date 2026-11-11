#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Descarga sistemática de Memorias Anuales desde el sitio público de la
Comisión para el Mercado Financiero (CMF) de Chile.

Fuente consultada: la ficha de cada entidad fiscalizada en
    https://www.cmfchile.cl/institucional/mercados/entidad.php
pestaña "Memoria Anual" (pestania=49).

QUÉ HACE
--------
Reproduce, para cada entidad y cada año del rango indicado, la secuencia
manual que se hace en el navegador:
  1) abre la ficha de la entidad (por RUT),
  2) selecciona el año en la pestaña "Memoria Anual",
  3) localiza en el HTML de respuesta el enlace de descarga que el propio
     sitio genera (firmado con un token de sesión, vía
     /sitio/aplic/serdoc/ver_sgd.php), y
  4) descarga el PDF a disco con un nombre ordenado, dejando además un
     manifiesto (CSV) con lo efectivamente descargado.

A diferencia del script de Estados Financieros, la pestaña de Memoria Anual
no distingue por mes, tipo de balance (Consolidado/Individual) ni tipo de
norma (IFRS/Norma Chilena): solo por año. Por eso la consulta al servidor
solo envía el año ("aa").

DIFERENCIA CLAVE DE ORGANIZACIÓN DE CARPETAS
---------------------------------------------
A pedido, aquí TODOS los archivos de una misma empresa (RUT) quedan en UNA
sola carpeta (una por entidad), y no en subcarpetas separadas por año. El
año queda identificado en el nombre del archivo.

ADVERTENCIAS IMPORTANTES
-------------------------
- El enlace de descarga incluye un token firmado por el servidor, válido
  solo para la sesión/consulta que lo generó. NO se puede precomputar ni
  reutilizar de una ejecución a otra: el script repite la consulta (POST) y
  extrae el enlace vigente cada vez.
- El sitio de la CMF puede cambiar su estructura (nombres de campos, rutas)
  sin aviso. Si el script deja de encontrar enlaces, conviene revisar a mano
  la página y ajustar las constantes/funciones marcadas más abajo.
- Este script solo automatiza el acceso a información pública, sin eludir
  autenticación ni controles de acceso. Se incluye una pausa entre
  solicitudes (--sleep) para no sobrecargar la infraestructura del
  regulador; se recomienda no reducirla agresivamente.
- Para tipos de entidad distintos de emisores de valores de oferta pública
  (bancos, seguros, fondos, entidades informantes Ley 20.382, etc.) cambian
  simultáneamente TRES parámetros: "mercado", "tipoentidad" y "vig", no solo
  "tipoentidad". Por ejemplo, un emisor de valores típico usa
  mercado=V, tipoentidad=RVEMI, vig=NV; una "Entidad Informante Ley 20.382"
  usa en cambio mercado=O, tipoentidad=RGEIN, vig=VI. Estos tres valores se
  obtienen navegando manualmente a la ficha de una entidad de ese registro y
  copiando los parámetros de la URL (aparecen en cualquier enlace de la
  ficha, p.ej. al pasar a la pestaña "Sanciones"). Se exponen como
  --mercado/--tipoentidad/--vig en la CLI (o como columnas del CSV).
  Se verificó que la pestaña "Memoria Anual" corresponde a pestania=49 tanto
  para RVEMI (mercado=V) como para RGEIN (mercado=O); si para otro registro
  no calzara, se puede ajustar con --pestania.

REQUISITOS
----------
    pip install requests beautifulsoup4

USO BÁSICO
----------
    # Un emisor, memorias entre 2015 y 2025:
    python descargar_memorias_cmf.py --rut 99511240 --anio-desde 2015 --anio-hasta 2025

    # Varios emisores desde un archivo CSV (columnas: rut,nombre,tipoentidad,mercado,vig):
    python descargar_memorias_cmf.py --ruts-file emisores.csv --anio-desde 2015 --anio-hasta 2025
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Constantes del sitio CMF
# ---------------------------------------------------------------------------

BASE_URL = "https://www.cmfchile.cl"
ENTIDAD_URL = f"{BASE_URL}/institucional/mercados/entidad.php"
PESTANIA_MEMORIA_ANUAL = "49"

# NOTA sobre el enlace de descarga: para memorias más antiguas (se observó
# hasta ~2015) el sitio usa un endpoint legado "/sitio/ver_doc.php?<token
# de nombre variable>" en vez de "/sitio/aplic/serdoc/ver_sgd.php" que usan
# las memorias más recientes. Como el nombre del parámetro del token cambia
# de una consulta a otra (no es un nombre fijo), NO se filtra por fragmento
# de URL: se toma cualquier enlace presente en la fila de la tabla, y se
# confía en la estructura estable de columnas ("Tipo de documento" /
# "Fecha Envío" / "Ver archivo") para saber que es un enlace de descarga.

# Documentos que interesa descargar y el sufijo con que se nombra el archivo.
# El texto de la izquierda debe calzar (sin espacios extra) con el contenido
# de la columna "Tipo de documento" tal como aparece en la página de la CMF.
# Algunas entidades reportan variantes distintas de "Memoria Anual"; si el
# script no encuentra nada pese a que la tabla muestra filas, revisar el
# texto exacto de esa columna y agregarlo aquí.
DOCUMENTOS_OBJETIVO = {
    "Memoria Anual": "Memoria_Anual",
    # Descomentar si además se necesitan estas variantes:
    # "Memoria Integrada": "Memoria_Integrada",
    # "Memoria de Sostenibilidad": "Memoria_Sostenibilidad",
    # "Reporte Integrado": "Reporte_Integrado",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "es-CL,es;q=0.9",
}

REINTENTOS_MAX = 3
ESPERA_ENTRE_REINTENTOS_SEG = 3

log = logging.getLogger("cmf_descarga_memorias")


# ---------------------------------------------------------------------------
# Modelo de datos
# ---------------------------------------------------------------------------

@dataclass
class Entidad:
    rut: str                    # RUT SIN dígito verificador, ej. "99511240"
    nombre: str = ""            # se completa automáticamente si viene vacío
    tipoentidad: str = "RVEMI"  # RVEMI = emisores de valores de oferta pública
    mercado: str = "V"          # V = valores; otros registros usan otros códigos (ver más abajo)
    vig: str = "NV"             # "vigencia": varía según el registro (ver más abajo)


@dataclass
class ResultadoDescarga:
    rut: str
    nombre: str
    anio: int
    documento: str
    archivo: str
    bytes: int
    url: str
    estado: str  # "OK", "SIN_ENLACE", "ERROR"


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def slugify(texto: str) -> str:
    """Convierte un texto libre en un fragmento seguro para nombre de archivo."""
    texto = unicodedata.normalize("NFKD", texto)
    texto = texto.encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"[^A-Za-z0-9]+", "_", texto).strip("_")
    return texto or "SIN_NOMBRE"


def solicitud_con_reintentos(session: requests.Session, metodo: str, url: str, **kwargs) -> requests.Response:
    """Envuelve session.get/post con reintentos simples ante errores transitorios."""
    ultimo_error: Optional[Exception] = None
    for intento in range(1, REINTENTOS_MAX + 1):
        try:
            resp = session.request(metodo, url, timeout=kwargs.pop("timeout", 30), **kwargs)
            resp.raise_for_status()
            return resp
        except (requests.RequestException,) as exc:
            ultimo_error = exc
            log.warning(
                "Intento %d/%d falló para %s %s: %s",
                intento, REINTENTOS_MAX, metodo, url, exc,
            )
            if intento < REINTENTOS_MAX:
                time.sleep(ESPERA_ENTRE_REINTENTOS_SEG)
    assert ultimo_error is not None
    raise ultimo_error


# ---------------------------------------------------------------------------
# Interacción con el sitio CMF
# ---------------------------------------------------------------------------

def obtener_ficha_entidad(session: requests.Session, entidad: Entidad, pestania: str) -> BeautifulSoup:
    """GET inicial de la ficha (pestaña Memoria Anual) de la entidad.

    Sirve para (a) validar que el RUT/tipoentidad existen, (b) obtener la
    razón social si no fue provista, y (c) establecer cookies de sesión.
    """
    params = {
        "mercado": entidad.mercado,
        "rut": entidad.rut,
        "grupo": "",
        "tipoentidad": entidad.tipoentidad,
        "row": "",
        "vig": entidad.vig,
        "control": "svs",
        "pestania": pestania,
    }
    resp = solicitud_con_reintentos(session, "GET", ENTIDAD_URL, params=params, headers=HEADERS)
    return BeautifulSoup(resp.text, "html.parser")


def extraer_razon_social(soup: BeautifulSoup) -> str:
    texto = soup.get_text(" ", strip=True)
    m = re.search(r"Razón Social:\s*([^\n]+?)\s+RUT:", texto)
    if m:
        return m.group(1).strip()
    # Alternativa: buscar el h1/h3 con el nombre de la entidad
    for tag in soup.find_all(["h1", "h2", "h3"]):
        candidato = tag.get_text(strip=True)
        if candidato and candidato.isupper():
            return candidato
    return ""


def consultar_anio(
    session: requests.Session,
    entidad: Entidad,
    anio: int,
    pestania: str,
) -> BeautifulSoup:
    """POST que reproduce el clic en "Consultar" para un año específico
    dentro de la pestaña Memoria Anual (que solo pide el año, "aa")."""
    params = {
        "mercado": entidad.mercado,
        "rut": entidad.rut,
        "grupo": "",
        "tipoentidad": entidad.tipoentidad,
        "row": "",
        "vig": entidad.vig,
        "control": "svs",
        "pestania": pestania,
    }
    data = {
        "aa": str(anio),
    }
    resp = solicitud_con_reintentos(
        session, "POST", ENTIDAD_URL, params=params, data=data, headers=HEADERS
    )
    resp.encoding = resp.encoding or "utf-8"
    return BeautifulSoup(resp.text, "html.parser")


def extraer_enlaces_documentos(soup: BeautifulSoup, url_base_respuesta: str) -> dict[str, str]:
    """Extrae {tipo_documento: url_absoluta} a partir de la tabla de
    resultados. Cada fila tiene: [Tipo de documento, Fecha Envío, enlace
    "Descargar"]. El texto del propio enlace ("Descargar") no es
    descriptivo, por eso se usa el texto de la primera celda de la fila
    como clave.

    No se filtra por un fragmento fijo de URL (ver nota junto a
    DOCUMENTOS_OBJETIVO más arriba): basta con que la fila tenga 3 celdas
    (no es la fila de "No existen Registros...", que trae una sola celda
    con colspan) y que contenga un enlace."""
    enlaces: dict[str, str] = {}
    for fila in soup.find_all("tr"):
        celdas = fila.find_all("td")
        if len(celdas) < 3:
            continue  # encabezado, o fila de "No existen Registros..."
        a = fila.find("a", href=True)
        if a is None:
            continue
        tipo_documento = re.sub(r"\s+", " ", celdas[0].get_text(strip=True))
        enlaces[tipo_documento] = urljoin(url_base_respuesta, a["href"])
    return enlaces


def descargar_archivo(session: requests.Session, url: str, destino: Path) -> int:
    destino.parent.mkdir(parents=True, exist_ok=True)
    resp = solicitud_con_reintentos(session, "GET", url, headers=HEADERS, stream=True)
    total = 0
    with open(destino, "wb") as f:
        for chunk in resp.iter_content(chunk_size=1 << 16):
            f.write(chunk)
            total += len(chunk)
    return total


# ---------------------------------------------------------------------------
# Orquestación
# ---------------------------------------------------------------------------

def procesar_entidad_anio(
    session: requests.Session,
    entidad: Entidad,
    anio: int,
    pestania: str,
    carpeta_salida: Path,
) -> list[ResultadoDescarga]:
    resultados: list[ResultadoDescarga] = []

    soup = consultar_anio(session, entidad, anio, pestania)
    url_respuesta = f"{ENTIDAD_URL}?mercado={entidad.mercado}&rut={entidad.rut}"
    enlaces = extraer_enlaces_documentos(soup, url_respuesta)

    if not enlaces:
        log.info("  %s %s: sin resultados", entidad.rut, anio)
        resultados.append(
            ResultadoDescarga(
                entidad.rut, entidad.nombre, anio, "", "", 0, "", "SIN_ENLACE",
            )
        )
        return resultados

    # Todos los archivos de esta entidad van a UNA sola carpeta (sin
    # subcarpeta por año); el año queda identificado en el nombre del
    # archivo.
    empresa_slug = slugify(entidad.nombre or entidad.rut)
    carpeta_entidad = carpeta_salida / f"{entidad.rut}_{empresa_slug}"

    for tipo_documento, url_doc in enlaces.items():
        sufijo = DOCUMENTOS_OBJETIVO.get(tipo_documento)
        if sufijo is None:
            continue  # documento no solicitado (ver DOCUMENTOS_OBJETIVO)

        nombre_archivo = f"{anio}_{sufijo}.pdf"
        destino = carpeta_entidad / nombre_archivo

        try:
            tam = descargar_archivo(session, url_doc, destino)
            log.info("  OK  %s -> %s (%.1f KB)", tipo_documento, destino, tam / 1024)
            resultados.append(
                ResultadoDescarga(
                    entidad.rut, entidad.nombre, anio, tipo_documento,
                    str(destino), tam, url_doc, "OK",
                )
            )
        except requests.RequestException as exc:
            log.error("  ERROR descargando %s: %s", tipo_documento, exc)
            resultados.append(
                ResultadoDescarga(
                    entidad.rut, entidad.nombre, anio, tipo_documento,
                    "", 0, url_doc, "ERROR",
                )
            )

    return resultados


def cargar_entidades_desde_csv(ruta: Path) -> list[Entidad]:
    entidades = []
    with open(ruta, newline="", encoding="utf-8-sig") as f:
        lector = csv.DictReader(f)
        for fila in lector:
            entidades.append(
                Entidad(
                    rut=fila["rut"].strip(),
                    nombre=(fila.get("nombre") or "").strip(),
                    tipoentidad=(fila.get("tipoentidad") or "RVEMI").strip(),
                    mercado=(fila.get("mercado") or "V").strip(),
                    vig=(fila.get("vig") or "NV").strip(),
                )
            )
    return entidades


def escribir_manifiesto(resultados: list[ResultadoDescarga], ruta: Path) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            ["rut", "nombre", "anio", "documento", "archivo", "bytes", "url", "estado"]
        )
        for r in resultados:
            w.writerow(
                [r.rut, r.nombre, r.anio, r.documento, r.archivo, r.bytes, r.url, r.estado]
            )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Descarga sistemática de Memorias Anuales desde el sitio de la CMF.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    grupo_entidades = p.add_mutually_exclusive_group(required=True)
    grupo_entidades.add_argument(
        "--rut", action="append", dest="ruts",
        help="RUT sin dígito verificador (repetible: --rut 111 --rut 222).",
    )
    grupo_entidades.add_argument(
        "--ruts-file", type=Path,
        help="CSV con columnas: rut,nombre,tipoentidad,mercado,vig (las 4 últimas opcionales).",
    )
    p.add_argument("--tipoentidad", default="RVEMI",
                    help="Código de tipo de entidad (solo aplica a --rut). "
                         "Ej.: RVEMI=emisores de valores, RGEIN=entidades informantes Ley 20.382.")
    p.add_argument("--mercado", default="V",
                    help="Código de mercado (solo aplica a --rut). Ej.: V=valores, O=otras entidades.")
    p.add_argument("--vig", default="NV",
                    help="Código de vigencia (solo aplica a --rut). Varía según el registro "
                         "(copiar del parámetro 'vig' en la URL de la ficha de la entidad).")
    p.add_argument("--pestania", default=PESTANIA_MEMORIA_ANUAL,
                    help="Número de pestaña de 'Memoria Anual'. Verificado en 49 para "
                         "RVEMI y RGEIN; ajustar solo si para otro registro no calza.")
    p.add_argument("--anio-desde", type=int, required=True)
    p.add_argument("--anio-hasta", type=int, required=True)
    p.add_argument("--salida", type=Path, default=Path("descargas_cmf_memorias"),
                    help="Carpeta de salida.")
    p.add_argument("--sleep", type=float, default=1.5,
                    help="Segundos de espera entre consultas (cortesía con el servidor).")
    p.add_argument("--verbose", action="store_true")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = construir_parser().parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.ruts_file:
        entidades = cargar_entidades_desde_csv(args.ruts_file)
    else:
        entidades = [
            Entidad(rut=r, tipoentidad=args.tipoentidad, mercado=args.mercado, vig=args.vig)
            for r in args.ruts
        ]

    session = requests.Session()
    todos_los_resultados: list[ResultadoDescarga] = []

    for entidad in entidades:
        log.info("=== Entidad RUT %s (%s) ===", entidad.rut, entidad.tipoentidad)
        try:
            soup_ficha = obtener_ficha_entidad(session, entidad, args.pestania)
        except requests.RequestException as exc:
            log.error("No se pudo abrir la ficha de RUT %s: %s", entidad.rut, exc)
            continue

        if not entidad.nombre:
            entidad.nombre = extraer_razon_social(soup_ficha) or entidad.rut
        log.info("Razón social: %s", entidad.nombre)

        for anio in range(args.anio_desde, args.anio_hasta + 1):
            log.info(" Año %s ...", anio)
            resultados = procesar_entidad_anio(
                session, entidad, anio, args.pestania, args.salida,
            )
            todos_los_resultados.extend(resultados)
            time.sleep(args.sleep)

    manifiesto = args.salida / "manifiesto_descargas_memorias.csv"
    escribir_manifiesto(todos_los_resultados, manifiesto)

    ok = sum(1 for r in todos_los_resultados if r.estado == "OK")
    sin_enlace = sum(1 for r in todos_los_resultados if r.estado == "SIN_ENLACE")
    con_error = sum(1 for r in todos_los_resultados if r.estado == "ERROR")
    log.info(
        "Listo. Descargas OK: %d | Años sin información: %d | Errores: %d",
        ok, sin_enlace, con_error,
    )
    log.info("Manifiesto: %s", manifiesto)

    return 0 if con_error == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

# EJEMPLO USO: python descargar_memorias_cmf.py --rut 96908930 --tipoentidad RGEIN --mercado O --vig VI --anio-desde 2009 --anio-hasta 2025 --salida descargas_cmf_memorias
