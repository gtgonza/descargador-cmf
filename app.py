#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Descargador CMF - interfaz web local.

Levanta un pequeño servidor en tu computador (http://127.0.0.1:8765) que
muestra un formulario para descargar Memorias Anuales y Estados Financieros
desde el sitio público de la CMF, usando los scripts
`descargar_memorias_cmf.py` y `descargar_eeff_cmf.py` que están en esta
misma carpeta.

No requiere Flask ni ningún framework: solo la librería estándar de Python
más `requests` y `beautifulsoup4` (las mismas que ya usan los scripts).

USO
---
    pip install requests beautifulsoup4
    python app.py

Luego se abre solo el navegador. Si no, entrar a http://127.0.0.1:8765
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import logging
import mimetypes
import os
import re
import queue
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import zipfile
from dataclasses import asdict, is_dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

AQUI = Path(__file__).resolve().parent

# Cuando la app se empaqueta con PyInstaller, los archivos que la acompañan
# (interfaz.html y los dos scripts) quedan dentro del ejecutable y se
# extraen a una carpeta temporal que PyInstaller expone en sys._MEIPASS.
RECURSOS = Path(getattr(sys, "_MEIPASS", AQUI))
EMPAQUETADO = hasattr(sys, "_MEIPASS")

PUERTO_POR_DEFECTO = 8765


# ---------------------------------------------------------------------------
# Carga de los dos scripts como módulos (sin modificarlos)
# ---------------------------------------------------------------------------

def _cargar_modulo(nombre: str, archivo: str):
    ruta = RECURSOS / archivo
    if not ruta.exists():
        raise SystemExit(
            f"No se encontró '{archivo}' junto a app.py.\n"
            f"Deja los tres archivos en la misma carpeta."
        )
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nombre] = modulo
    spec.loader.exec_module(modulo)
    return modulo


mem = _cargar_modulo("cmf_memorias", "descargar_memorias_cmf.py")
eeff = _cargar_modulo("cmf_eeff", "descargar_eeff_cmf.py")
buscador = _cargar_modulo("buscador_cmf", "buscador_cmf.py")

try:
    import requests
except ImportError:  # pragma: no cover
    raise SystemExit("Falta la librería 'requests'. Instala con: pip install requests beautifulsoup4")


# ---------------------------------------------------------------------------
# Estado del trabajo en curso
# ---------------------------------------------------------------------------

class Trabajo:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.corriendo = False
        self.cancelar = False
        self.log: list[str] = []
        self.resultados: list[dict] = []
        self.hechos = 0
        self.total = 0
        self.etapa = ""
        self.error = ""
        self.terminado = False
        self.carpeta_salida = ""
        self.manifiestos: list[str] = []
        self.inicio = 0.0

    # -- log -------------------------------------------------------------
    def anotar(self, texto: str) -> None:
        marca = time.strftime("%H:%M:%S")
        with self.lock:
            self.log.append(f"{marca}  {texto}")
            if len(self.log) > 4000:
                del self.log[:1000]

    def avanzar(self, etapa: str = "") -> None:
        with self.lock:
            self.hechos += 1
            if etapa:
                self.etapa = etapa

    def instantanea(self, desde: int = 0) -> dict:
        with self.lock:
            return {
                "corriendo": self.corriendo,
                "terminado": self.terminado,
                "cancelado": self.cancelar,
                "hechos": self.hechos,
                "total": self.total,
                "etapa": self.etapa,
                "error": self.error,
                "carpeta": self.carpeta_salida,
                "log": self.log[desde:],
                "log_total": len(self.log),
                "resultados": self.resultados if self.terminado else [],
                "segundos": round(time.time() - self.inicio, 1) if self.inicio else 0,
            }


TRABAJO = Trabajo()


class _HandlerLog(logging.Handler):
    """Redirige el logging de los scripts originales al log de la interfaz."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            TRABAJO.anotar(record.getMessage())
        except Exception:
            pass


def _configurar_logs() -> None:
    h = _HandlerLog()
    h.setLevel(logging.INFO)
    for nombre in ("cmf_descarga", "cmf_descarga_memorias"):
        lg = logging.getLogger(nombre)
        lg.setLevel(logging.INFO)
        lg.handlers = [h]
        lg.propagate = False


_configurar_logs()


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

# Un RUT se considera válido para consultar si tiene al menos esta cantidad de
# dígitos (sin verificador). Las entidades fiscalizadas por la CMF son personas
# jurídicas, cuyos RUT tienen 7 u 8 dígitos; el umbral sirve para descartar un
# dígito verificador que haya quedado suelto.
DIGITOS_MINIMOS_RUT = 6


def parsear_ruts_texto(texto: str) -> list[str]:
    """Convierte el texto del formulario en una lista de RUT sin verificador.

    Los separadores entre entidades son el salto de línea y la coma (o el punto
    y coma); el espacio NO separa por sí solo, porque es normal escribir el RUT
    con espacios alrededor del guion:

        "91337000 - 7"      -> ["91337000"]        (una entidad, no dos)
        "91.337.000-7"      -> ["91337000"]
        "99511240, 9690893" -> ["99511240", "9690893"]

    Aun así, si después de normalizar el guion quedan varios bloques separados
    por espacios en una misma línea, se tratan como entidades distintas
    ("99511240 96908930"), y los bloques demasiado cortos para ser un RUT se
    descartan (es el caso de un dígito verificador escrito suelto).
    """
    ruts: list[str] = []
    for linea in re.split(r"[\n\r,;]+", texto or ""):
        linea = linea.strip()
        if not linea:
            continue
        linea = re.sub(r"\s*-\s*", "-", linea)   # "91337000 - 7" -> "91337000-7"
        linea = linea.replace(".", "")
        for bloque in linea.split():
            bloque = re.sub(r"-[0-9kK]$", "", bloque)   # quita el verificador
            bloque = re.sub(r"[^0-9]", "", bloque)
            if len(bloque) >= DIGITOS_MINIMOS_RUT:
                ruts.append(bloque)
    # sin duplicados, conservando el orden
    vistos = set()
    salida = []
    for r in ruts:
        if r not in vistos:
            vistos.add(r)
            salida.append(r)
    return salida


def entidades_desde_csv_texto(texto: str, defaults: dict) -> list:
    """Lee un CSV pegado/subido con columnas rut,nombre,tipoentidad,mercado,vig."""
    f = io.StringIO(texto.lstrip("﻿"))
    muestra = texto[:2000]
    try:
        dialecto = csv.Sniffer().sniff(muestra, delimiters=",;\t")
    except Exception:
        dialecto = csv.excel
    lector = csv.DictReader(f, dialect=dialecto)
    entidades = []
    for fila in lector:
        fila = { (k or "").strip().lower(): (v or "").strip() for k, v in fila.items() }
        rut_crudo = fila.get("rut") or fila.get("r.u.t.") or ""
        rut = (parsear_ruts_texto(rut_crudo) or [""])[0]
        if not rut:
            continue
        entidades.append({
            "rut": rut,
            "nombre": fila.get("nombre", ""),
            "tipoentidad": fila.get("tipoentidad") or defaults["tipoentidad"],
            "mercado": fila.get("mercado") or defaults["mercado"],
            "vig": fila.get("vig") or defaults["vig"],
        })
    return entidades


def escribir_manifiesto_dicts(filas: list[dict], columnas: list[str], ruta: Path) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=columnas, extrasaction="ignore")
        w.writeheader()
        for fila in filas:
            w.writerow(fila)


def a_dict(obj) -> dict:
    return asdict(obj) if is_dataclass(obj) else dict(obj)


def salida_por_defecto() -> str:
    return str(Path.home() / "Descargas_CMF")


def hay_selector() -> bool:
    """True si este equipo puede mostrar el diálogo nativo de carpetas."""
    try:
        import tkinter  # noqa: F401
        from tkinter import filedialog  # noqa: F401
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Puente con el hilo principal
#
# Los diálogos nativos (tkinter) deben abrirse en el hilo principal del
# proceso -- en macOS es obligatorio y en Windows es lo prudente. Como cada
# petición HTTP se atiende en su propio hilo, se encolan aquí y el bucle
# principal de main() las ejecuta y devuelve el resultado.
# ---------------------------------------------------------------------------

COLA_ESCRITORIO: "queue.Queue" = queue.Queue()


def pedir_al_hilo_principal(funcion, *args, espera: float = 300.0):
    respuesta: "queue.Queue" = queue.Queue(1)
    COLA_ESCRITORIO.put((funcion, args, respuesta))
    try:
        return respuesta.get(timeout=espera)
    except queue.Empty:
        return {"error": "El selector de carpetas no respondió a tiempo."}


def _elegir_carpeta(inicial: str) -> dict:
    """Abre el diálogo nativo 'Examinar...' y devuelve la ruta elegida."""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception:
        return {"error": "Este equipo no tiene disponible el selector de carpetas; "
                         "escribe la ruta a mano."}

    raiz = tk.Tk()
    raiz.withdraw()
    try:
        # Sin esto la ventana del diálogo puede quedar detrás del navegador.
        raiz.attributes("-topmost", True)
        raiz.update()
    except Exception:
        pass

    partida = inicial.strip() or salida_por_defecto()
    while partida and not Path(partida).is_dir():
        padre = str(Path(partida).parent)
        partida = "" if padre == partida else padre

    try:
        ruta = filedialog.askdirectory(
            title="Elige la carpeta donde guardar las descargas",
            initialdir=partida or str(Path.home()),
            mustexist=False,
        )
    finally:
        try:
            raiz.destroy()
        except Exception:
            pass

    return {"ruta": ruta or ""}


def abrir_en_explorador(ruta: str) -> dict:
    if not (ruta or "").strip():
        return {"error": "Todavía no hay una carpeta de descargas que abrir."}

    carpeta = Path(ruta).expanduser()
    try:
        carpeta = carpeta.resolve()
    except Exception:
        pass
    if not carpeta.is_dir():
        return {"error": f"No se encontró la carpeta {carpeta}."}

    destino = str(carpeta)
    try:
        if sys.platform.startswith("win"):
            try:
                os.startfile(destino)  # type: ignore[attr-defined]
            except Exception:
                # Respaldo: algunas configuraciones de Windows fallan con
                # startfile pero abren bien invocando el Explorador.
                subprocess.Popen(["explorer.exe", destino])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", destino])
        else:
            subprocess.Popen(["xdg-open", destino])
    except Exception as exc:  # noqa: BLE001
        return {"error": f"No se pudo abrir {destino}: {exc}"}
    return {"ok": True, "ruta": destino}


# ---------------------------------------------------------------------------
# Ejecución del trabajo
# ---------------------------------------------------------------------------

def ejecutar(cfg: dict) -> None:
    try:
        _ejecutar(cfg)
    except Exception as exc:  # noqa: BLE001
        TRABAJO.anotar(f"ERROR FATAL: {exc}")
        TRABAJO.anotar(traceback.format_exc())
        with TRABAJO.lock:
            TRABAJO.error = str(exc)
    finally:
        with TRABAJO.lock:
            TRABAJO.corriendo = False
            TRABAJO.terminado = True


def _ejecutar(cfg: dict) -> None:
    # resolve() la deja absoluta: si el usuario escribió una ruta relativa, los
    # archivos deben quedar en un lugar identificable y "Abrir carpeta" tiene que
    # poder encontrarlo después.
    salida = Path(cfg["salida"]).expanduser().resolve()
    salida.mkdir(parents=True, exist_ok=True)

    anio_desde = int(cfg["anio_desde"])
    anio_hasta = int(cfg["anio_hasta"])
    if anio_hasta < anio_desde:
        anio_desde, anio_hasta = anio_hasta, anio_desde
    anios = list(range(anio_desde, anio_hasta + 1))

    quiere_memorias = "memorias" in cfg["tipos"]
    quiere_eeff = "eeff" in cfg["tipos"]

    meses = [m.strip().zfill(2) for m in str(cfg.get("meses", "12")).split(",") if m.strip()]
    tipo_balance = cfg.get("tipo_balance", "C")
    norma = cfg.get("tipo_norma", "AUTO")
    normas = ["IFRS", "NCH"] if norma == "AUTO" else [norma]
    sleep = float(cfg.get("sleep", 1.5))

    entidades_cfg = cfg["entidades"]
    total = 0
    if quiere_memorias:
        total += len(entidades_cfg) * len(anios)
    if quiere_eeff:
        total += len(entidades_cfg) * len(anios) * len(meses)

    with TRABAJO.lock:
        TRABAJO.total = total
        TRABAJO.carpeta_salida = str(salida)

    TRABAJO.anotar(f"Carpeta de salida: {salida}")
    TRABAJO.anotar(
        f"{len(entidades_cfg)} entidad(es) · años {anio_desde}-{anio_hasta} · "
        f"{'Memorias' if quiere_memorias else ''}"
        f"{' + ' if quiere_memorias and quiere_eeff else ''}"
        f"{'EEFF' if quiere_eeff else ''}"
    )

    res_mem: list[dict] = []
    res_eeff: list[dict] = []
    session = requests.Session()

    for ec in entidades_cfg:
        if TRABAJO.cancelar:
            break

        # --- Memorias -----------------------------------------------------
        if quiere_memorias:
            ent = mem.Entidad(
                rut=ec["rut"], nombre=ec.get("nombre", ""),
                tipoentidad=ec["tipoentidad"], mercado=ec["mercado"], vig=ec["vig"],
            )
            TRABAJO.anotar(f"=== MEMORIAS · RUT {ent.rut} ({ent.tipoentidad}) ===")
            try:
                ficha = mem.obtener_ficha_entidad(session, ent, cfg.get("pestania", "49"))
                if not ent.nombre:
                    ent.nombre = mem.extraer_razon_social(ficha) or ent.rut
                TRABAJO.anotar(f"Razón social: {ent.nombre}")
            except Exception as exc:  # noqa: BLE001
                TRABAJO.anotar(f"No se pudo abrir la ficha de RUT {ent.rut}: {exc}")
                res_mem.append({
                    "rut": ent.rut, "nombre": ent.nombre or ent.rut, "anio": "",
                    "documento": "No se pudo abrir la ficha de la entidad",
                    "archivo": "", "bytes": 0, "url": "", "estado": "ERROR",
                })
                with TRABAJO.lock:
                    TRABAJO.hechos += len(anios)
                ent = None

            if ent is not None:
                for anio in anios:
                    if TRABAJO.cancelar:
                        break
                    TRABAJO.avanzar(f"Memorias · {ent.nombre} · {anio}")
                    TRABAJO.anotar(f" Año {anio} ...")
                    try:
                        r = mem.procesar_entidad_anio(
                            session, ent, anio, cfg.get("pestania", "49"), salida
                        )
                        res_mem.extend(a_dict(x) for x in r)
                    except Exception as exc:  # noqa: BLE001
                        TRABAJO.anotar(f"  ERROR {anio}: {exc}")
                        res_mem.append({
                            "rut": ent.rut, "nombre": ent.nombre, "anio": anio,
                            "documento": "", "archivo": "", "bytes": 0,
                            "url": "", "estado": "ERROR",
                        })
                    time.sleep(sleep)

        # --- Estados financieros -----------------------------------------
        if quiere_eeff and not TRABAJO.cancelar:
            ent2 = eeff.Entidad(
                rut=ec["rut"], nombre=ec.get("nombre", ""),
                tipoentidad=ec["tipoentidad"], mercado=ec["mercado"], vig=ec["vig"],
            )
            TRABAJO.anotar(f"=== EEFF · RUT {ent2.rut} ({ent2.tipoentidad}) ===")
            try:
                ficha = eeff.obtener_ficha_entidad(session, ent2)
                if not ent2.nombre:
                    ent2.nombre = eeff.extraer_razon_social(ficha) or ent2.rut
                TRABAJO.anotar(f"Razón social: {ent2.nombre}")
            except Exception as exc:  # noqa: BLE001
                TRABAJO.anotar(f"No se pudo abrir la ficha de RUT {ent2.rut}: {exc}")
                res_eeff.append({
                    "rut": ent2.rut, "nombre": ent2.nombre or ent2.rut, "anio": "",
                    "mes": "", "tipo_balance": tipo_balance, "tipo_norma": "/".join(normas),
                    "documento": "No se pudo abrir la ficha de la entidad",
                    "archivo": "", "bytes": 0, "url": "", "estado": "ERROR",
                })
                with TRABAJO.lock:
                    TRABAJO.hechos += len(anios) * len(meses)
                ent2 = None

            if ent2 is not None:
                for anio in anios:
                    if TRABAJO.cancelar:
                        break
                    for m in meses:
                        if TRABAJO.cancelar:
                            break
                        TRABAJO.avanzar(f"EEFF · {ent2.nombre} · {m}/{anio}")
                        TRABAJO.anotar(f" Período {m}/{anio} ...")
                        try:
                            r = eeff.procesar_entidad_periodo(
                                session, ent2, m, anio, tipo_balance, normas, salida
                            )
                            res_eeff.extend(a_dict(x) for x in r)
                        except Exception as exc:  # noqa: BLE001
                            TRABAJO.anotar(f"  ERROR {m}/{anio}: {exc}")
                            res_eeff.append({
                                "rut": ent2.rut, "nombre": ent2.nombre, "anio": anio,
                                "mes": m, "tipo_balance": tipo_balance,
                                "tipo_norma": "/".join(normas), "documento": "",
                                "archivo": "", "bytes": 0, "url": "", "estado": "ERROR",
                            })
                        time.sleep(sleep)

    # --- Manifiestos --------------------------------------------------------
    manifiestos = []
    if res_mem:
        ruta = salida / "manifiesto_descargas_memorias.csv"
        escribir_manifiesto_dicts(
            res_mem,
            ["rut", "nombre", "anio", "documento", "archivo", "bytes", "url", "estado"],
            ruta,
        )
        manifiestos.append(str(ruta))
    if res_eeff:
        ruta = salida / "manifiesto_descargas.csv"
        escribir_manifiesto_dicts(
            res_eeff,
            ["rut", "nombre", "anio", "mes", "tipo_balance", "tipo_norma",
             "documento", "archivo", "bytes", "url", "estado"],
            ruta,
        )
        manifiestos.append(str(ruta))

    filas = []
    for r in res_mem:
        filas.append({
            "tipo": "Memoria", "rut": r.get("rut", ""), "nombre": r.get("nombre", ""),
            "periodo": str(r.get("anio", "")), "documento": r.get("documento", ""),
            "archivo": r.get("archivo", ""), "bytes": r.get("bytes", 0),
            "estado": r.get("estado", ""),
        })
    for r in res_eeff:
        filas.append({
            "tipo": "EEFF", "rut": r.get("rut", ""), "nombre": r.get("nombre", ""),
            "periodo": f"{r.get('mes','')}/{r.get('anio','')}",
            "documento": r.get("documento", ""), "archivo": r.get("archivo", ""),
            "bytes": r.get("bytes", 0), "estado": r.get("estado", ""),
        })

    ok = sum(1 for f in filas if f["estado"] == "OK")
    sin = sum(1 for f in filas if f["estado"] == "SIN_ENLACE")
    err = sum(1 for f in filas if f["estado"] == "ERROR")
    TRABAJO.anotar(
        f"{'CANCELADO. ' if TRABAJO.cancelar else 'Listo. '}"
        f"Descargas OK: {ok} | Períodos sin información: {sin} | Errores: {err}"
    )
    for mfto in manifiestos:
        TRABAJO.anotar(f"Manifiesto: {mfto}")

    with TRABAJO.lock:
        TRABAJO.resultados = filas
        TRABAJO.manifiestos = manifiestos


# ---------------------------------------------------------------------------
# Servidor HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "DescargadorCMF/1.0"

    def log_message(self, fmt, *args):  # silencio en consola
        pass

    # -- helpers ---------------------------------------------------------
    def _responder(self, codigo: int, cuerpo: bytes, ctype: str, extra: dict | None = None):
        self.send_response(codigo)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(cuerpo)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, datos, codigo: int = 200):
        self._responder(codigo, json.dumps(datos, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")

    def _leer_json(self) -> dict:
        largo = int(self.headers.get("Content-Length") or 0)
        if not largo:
            return {}
        return json.loads(self.rfile.read(largo).decode("utf-8"))

    # -- rutas -----------------------------------------------------------
    def do_GET(self):
        ruta = urlparse(self.path)
        if ruta.path in ("/", "/index.html"):
            html = (RECURSOS / "interfaz.html").read_text(encoding="utf-8")
            self._responder(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif ruta.path == "/api/estado":
            desde = int((parse_qs(ruta.query).get("desde") or ["0"])[0])
            self._json(TRABAJO.instantanea(desde))
        elif ruta.path == "/api/config":
            self._json({
                "salida_por_defecto": salida_por_defecto(),
                "selector": hay_selector(),
                "empaquetado": EMPAQUETADO,
            })
        elif ruta.path == "/api/zip":
            self._enviar_zip()
        elif ruta.path == "/api/buscar":
            # Buscador por nombre: entrega el RUT desde el listado público de la CMF.
            q = parse_qs(ruta.query)
            try:
                self._json({"resultados": buscador.buscar(
                    (q.get("q") or [""])[0][:80],
                    (q.get("tipoentidad") or ["RVEMI"])[0].strip(),
                    (q.get("mercado") or ["V"])[0].strip(),
                )})
            except Exception as exc:  # noqa: BLE001
                self._json({"error": f"No se pudo obtener el listado de entidades de la CMF: {exc}"}, 502)
        else:
            self._json({"error": "no encontrado"}, 404)

    def do_POST(self):
        ruta = urlparse(self.path)
        try:
            if ruta.path == "/api/iniciar":
                self._iniciar(self._leer_json())
            elif ruta.path == "/api/cancelar":
                with TRABAJO.lock:
                    TRABAJO.cancelar = True
                TRABAJO.anotar("Cancelación solicitada; terminando la consulta en curso...")
                self._json({"ok": True})
            elif ruta.path == "/api/elegir-carpeta":
                datos = self._leer_json()
                self._json(pedir_al_hilo_principal(
                    _elegir_carpeta, (datos.get("actual") or "")
                ))
            elif ruta.path == "/api/abrir-carpeta":
                datos = self._leer_json()
                # Manda la carpeta que se usó de verdad en la descarga; lo que
                # diga el formulario es solo un respaldo, porque el usuario pudo
                # haber editado ese campo después de descargar.
                self._json(abrir_en_explorador(
                    TRABAJO.carpeta_salida or (datos.get("ruta") or "")
                ))
            elif ruta.path == "/api/salir":
                self._json({"ok": True})
                threading.Thread(target=lambda: (time.sleep(0.5), os._exit(0))).start()
            else:
                self._json({"error": "no encontrado"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": str(exc)}, 400)

    # -- acciones ---------------------------------------------------------
    def _iniciar(self, cfg: dict):
        if TRABAJO.corriendo:
            self._json({"error": "Ya hay una descarga en curso."}, 409)
            return

        defaults = {
            "tipoentidad": (cfg.get("tipoentidad") or "RVEMI").strip(),
            "mercado": (cfg.get("mercado") or "V").strip(),
            "vig": (cfg.get("vig") or "NV").strip(),
        }

        entidades = []
        if cfg.get("csv_texto"):
            entidades = entidades_desde_csv_texto(cfg["csv_texto"], defaults)
        else:
            for r in parsear_ruts_texto(cfg.get("ruts", "")):
                entidades.append({"rut": r, "nombre": "", **defaults})

        if not entidades:
            self._json({"error": "No se reconoció ningún RUT válido."}, 400)
            return
        if not cfg.get("tipos"):
            self._json({"error": "Elige al menos un tipo de documento."}, 400)
            return

        salida = (cfg.get("salida") or "").strip() or salida_por_defecto()
        cfg["salida"] = salida
        cfg["entidades"] = entidades

        TRABAJO.reset()
        with TRABAJO.lock:
            TRABAJO.corriendo = True
            TRABAJO.inicio = time.time()
        threading.Thread(target=ejecutar, args=(cfg,), daemon=True).start()
        self._json({"ok": True, "entidades": len(entidades), "salida": salida})

    def _enviar_zip(self):
        carpeta = Path(TRABAJO.carpeta_salida or "")
        if not carpeta.exists():
            self._json({"error": "Todavía no hay carpeta de descargas."}, 404)
            return
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for archivo in sorted(carpeta.rglob("*")):
                if archivo.is_file():
                    z.write(archivo, archivo.relative_to(carpeta))
        datos = buf.getvalue()
        nombre = f"{carpeta.name or 'descargas_cmf'}.zip"
        self._responder(200, datos, "application/zip",
                        {"Content-Disposition": f'attachment; filename="{nombre}"'})


def puerto_libre(preferido: int) -> int:
    for p in range(preferido, preferido + 20):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return preferido


def main() -> None:
    puerto = puerto_libre(int(os.environ.get("PUERTO", PUERTO_POR_DEFECTO)))
    url = f"http://127.0.0.1:{puerto}"
    servidor = ThreadingHTTPServer(("127.0.0.1", puerto), Handler)
    print("=" * 60)
    print("  Descargador CMF")
    print(f"  Abre esta dirección en tu navegador:  {url}")
    print("  Para cerrar, presiona Ctrl+C en esta ventana.")
    print("=" * 60)
    try:
        webbrowser.open(url)
    except Exception:
        pass

    # El servidor corre en segundo plano; el hilo principal queda libre para
    # atender los diálogos nativos que pida la interfaz (ver COLA_ESCRITORIO).
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        while True:
            try:
                funcion, args, respuesta = COLA_ESCRITORIO.get(timeout=0.3)
            except queue.Empty:
                continue
            try:
                respuesta.put(funcion(*args))
            except Exception as exc:  # noqa: BLE001
                respuesta.put({"error": str(exc)})
    except KeyboardInterrupt:
        print("\nCerrando...")


if __name__ == "__main__":
    main()
