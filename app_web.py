#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Descargador CMF - versión web (para alojar en un servidor).

Es la misma lógica de `app.py`, pero pensada para que varias personas la usen
a la vez desde un enlace, sin instalar nada:

  * cada consulta es un trabajo independiente, identificado por un código
    aleatorio que solo conoce el navegador que la inició;
  * los archivos se guardan en una carpeta temporal del servidor y se entregan
    en un ZIP; se borran solos pasado un tiempo;
  * no hay selector de carpetas ni "Abrir carpeta" (no tienen sentido en un
    servidor);
  * opcionalmente pide una clave de acceso (variable de entorno CLAVE_ACCESO).

`app.py` y los dos scripts `descargar_*.py` NO se modifican: este archivo los
importa y reutiliza.

VARIABLES DE ENTORNO
--------------------
    PORT             puerto (lo fija el servicio de hosting; por defecto 8765)
    CLAVE_ACCESO     si se define, la página pide esta clave antes de usarse
    MAX_TRABAJOS     consultas simultáneas permitidas            (defecto 3)
    MAX_CONSULTAS    consultas a la CMF por trabajo              (defecto 300)
    MAX_MB           tamaño máximo de un trabajo, en MB          (defecto 1500)
    HORAS_RETENCION  horas que se conservan los archivos         (defecto 2)

USO LOCAL (para probar)
-----------------------
    pip install -r requirements.txt
    python app_web.py
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import app  # reutiliza la lógica de la versión local (no abre nada al importarse)
import buscador_cmf

PUERTO = int(os.environ.get("PORT", "8765"))
CLAVE = os.environ.get("CLAVE_ACCESO", "").strip()
MAX_TRABAJOS = int(os.environ.get("MAX_TRABAJOS", "3"))
MAX_CONSULTAS = int(os.environ.get("MAX_CONSULTAS", "300"))
MAX_MB = int(os.environ.get("MAX_MB", "1500"))
HORAS_RETENCION = float(os.environ.get("HORAS_RETENCION", "2"))
PAUSA_MINIMA = 1.0
CUERPO_MAXIMO = 2 * 1024 * 1024  # bytes aceptados en un POST

# resolve(): la misma forma de ruta que usan los scripts al registrar archivos.
BASE = Path(tempfile.gettempdir()).resolve() / "descargador_cmf_web"
NOMBRE_COOKIE = "cmf_sesion"


# ---------------------------------------------------------------------------
# Un trabajo por consulta
#
# `app._ejecutar` y el registro de los scripts escriben en la variable global
# `app.TRABAJO`. Aquí se reemplaza por un intermediario que entrega, a cada
# hilo, el trabajo que ese hilo está ejecutando. Así la lógica de app.py corre
# sin cambios y las consultas simultáneas no se mezclan.
# ---------------------------------------------------------------------------

_LOCAL = threading.local()
_HUERFANO = app.Trabajo()  # recibe lo que se anote fuera de un trabajo


def _actual() -> "app.Trabajo":
    return getattr(_LOCAL, "trabajo", _HUERFANO)


class _TrabajoPorHilo:
    def __getattr__(self, nombre):
        return getattr(_actual(), nombre)

    def __setattr__(self, nombre, valor):
        setattr(_actual(), nombre, valor)


app.TRABAJO = _TrabajoPorHilo()

TRABAJOS: dict[str, "app.Trabajo"] = {}
CANDADO = threading.Lock()


def _activos() -> int:
    return sum(1 for t in TRABAJOS.values() if t.corriendo)


def _correr(trabajo: "app.Trabajo", cfg: dict) -> None:
    _LOCAL.trabajo = trabajo
    try:
        app.ejecutar(cfg)
    finally:
        trabajo.fin = time.time()


def _peso_mb(carpeta: Path) -> float:
    total = 0
    try:
        for a in carpeta.rglob("*"):
            if a.is_file():
                total += a.stat().st_size
    except OSError:
        pass
    return total / 1048576


def _aseo() -> None:
    """Corta los trabajos que exceden el tamaño y borra los vencidos."""
    while True:
        time.sleep(20)
        ahora = time.time()
        with CANDADO:
            items = list(TRABAJOS.items())
        for ident, t in items:
            carpeta = BASE / ident
            if t.corriendo:
                if not t.cancelar and _peso_mb(carpeta) > MAX_MB:
                    t.cancelar = True
                    t.anotar(f"Se alcanzó el máximo de {MAX_MB} MB por consulta; "
                             f"se detiene aquí. Divide la consulta en partes.")
            elif ahora - getattr(t, "fin", ahora) > HORAS_RETENCION * 3600:
                shutil.rmtree(carpeta, ignore_errors=True)
                with CANDADO:
                    TRABAJOS.pop(ident, None)


# ---------------------------------------------------------------------------
# Clave de acceso
# ---------------------------------------------------------------------------

def _ficha_sesion() -> str:
    return hmac.new(CLAVE.encode("utf-8"), b"descargador-cmf-sesion",
                    hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Servidor HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "DescargadorCMFWeb/1.0"

    def log_message(self, fmt, *args):
        pass

    # -- helpers ---------------------------------------------------------
    def _responder(self, codigo: int, cuerpo: bytes, ctype: str, extra: dict | None = None):
        self.send_response(codigo)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(cuerpo)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, datos, codigo: int = 200, extra: dict | None = None):
        self._responder(codigo, json.dumps(datos, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", extra)

    def _leer_json(self) -> dict:
        largo = int(self.headers.get("Content-Length") or 0)
        if not largo:
            return {}
        if largo > CUERPO_MAXIMO:
            raise ValueError("La solicitud es demasiado grande.")
        datos = json.loads(self.rfile.read(largo).decode("utf-8"))
        return datos if isinstance(datos, dict) else {}

    def _autorizado(self) -> bool:
        if not CLAVE:
            return True
        for parte in (self.headers.get("Cookie") or "").split(";"):
            nombre, _, valor = parte.strip().partition("=")
            if nombre == NOMBRE_COOKIE and hmac.compare_digest(valor, _ficha_sesion()):
                return True
        return False

    def _trabajo(self, ident: str):
        with CANDADO:
            return TRABAJOS.get(ident or "")

    # -- rutas -----------------------------------------------------------
    def do_GET(self):
        ruta = urlparse(self.path)
        consulta = parse_qs(ruta.query)
        ident = (consulta.get("id") or [""])[0]

        if ruta.path in ("/", "/index.html"):
            html = (app.RECURSOS / "interfaz_web.html").read_text(encoding="utf-8")
            self._responder(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif ruta.path == "/salud":
            self._json({"ok": True})
        elif ruta.path == "/api/config":
            self._json({
                "requiere_clave": bool(CLAVE),
                "autorizado": self._autorizado(),
                "max_consultas": MAX_CONSULTAS,
                "pausa_minima": PAUSA_MINIMA,
                "horas_retencion": HORAS_RETENCION,
            })
        elif not self._autorizado():
            self._json({"error": "Falta la clave de acceso."}, 401)
        elif ruta.path == "/api/estado":
            t = self._trabajo(ident)
            if t is None:
                self._json({"error": "Esta consulta ya no está disponible en el servidor."}, 404)
                return
            try:
                desde = max(0, int((consulta.get("desde") or ["0"])[0]))
            except ValueError:
                desde = 0
            estado = t.instantanea(desde)
            # La ruta interna del servidor no se expone: ni el campo ni el registro.
            estado["carpeta"] = ""
            prefijo = str(BASE / ident) + os.sep
            estado["log"] = [linea.replace(prefijo, "") for linea in estado["log"]]
            self._json(estado)
        elif ruta.path == "/api/zip":
            self._enviar_zip(ident)
        elif ruta.path == "/api/buscar":
            self._buscar(consulta)
        else:
            self._json({"error": "no encontrado"}, 404)

    def do_POST(self):
        ruta = urlparse(self.path)
        ident = (parse_qs(ruta.query).get("id") or [""])[0]
        try:
            if ruta.path == "/api/entrar":
                self._entrar(self._leer_json())
            elif not self._autorizado():
                self._json({"error": "Falta la clave de acceso."}, 401)
            elif ruta.path == "/api/iniciar":
                self._iniciar(self._leer_json())
            elif ruta.path == "/api/cancelar":
                t = self._trabajo(ident)
                if t is None:
                    self._json({"error": "Esta consulta ya no está disponible."}, 404)
                    return
                t.cancelar = True
                t.anotar("Cancelación solicitada; terminando la consulta en curso...")
                self._json({"ok": True})
            else:
                self._json({"error": "no encontrado"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": str(exc)}, 400)

    # -- acciones ---------------------------------------------------------
    def _buscar(self, consulta: dict):
        """Busca entidades por nombre en el listado público del registro."""
        texto = (consulta.get("q") or [""])[0][:80]
        tipoentidad = (consulta.get("tipoentidad") or ["RVEMI"])[0].strip()
        mercado = (consulta.get("mercado") or ["V"])[0].strip()
        if not (tipoentidad.isalnum() and mercado.isalnum()
                and len(tipoentidad) <= 12 and len(mercado) <= 4):
            self._json({"error": "Los códigos del registro no son válidos."}, 400)
            return
        try:
            self._json({"resultados": buscador_cmf.buscar(texto, tipoentidad, mercado)})
        except Exception as exc:  # noqa: BLE001
            self._json({"error": f"No se pudo obtener el listado de entidades de la CMF: {exc}"}, 502)

    def _entrar(self, datos: dict):
        if not CLAVE:
            self._json({"ok": True})
            return
        if not hmac.compare_digest(str(datos.get("clave") or "").encode("utf-8"),
                                   CLAVE.encode("utf-8")):
            time.sleep(1.0)  # frena los intentos repetidos
            self._json({"error": "Clave incorrecta."}, 401)
            return
        cookie = (f"{NOMBRE_COOKIE}={_ficha_sesion()}; Path=/; HttpOnly; "
                  f"SameSite=Lax; Max-Age={30 * 24 * 3600}")
        if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            cookie += "; Secure"
        self._json({"ok": True}, extra={"Set-Cookie": cookie})

    def _iniciar(self, cfg: dict):
        defaults = {
            "tipoentidad": str(cfg.get("tipoentidad") or "RVEMI").strip(),
            "mercado": str(cfg.get("mercado") or "V").strip(),
            "vig": str(cfg.get("vig") or "NV").strip(),
        }
        if cfg.get("csv_texto"):
            entidades = app.entidades_desde_csv_texto(str(cfg["csv_texto"]), defaults)
        else:
            entidades = [{"rut": r, "nombre": "", **defaults}
                         for r in app.parsear_ruts_texto(str(cfg.get("ruts") or ""))]

        if not entidades:
            self._json({"error": "No se reconoció ningún RUT válido."}, 400)
            return
        tipos = [t for t in (cfg.get("tipos") or []) if t in ("memorias", "eeff")]
        if not tipos:
            self._json({"error": "Elige al menos un tipo de documento."}, 400)
            return

        anio_desde, anio_hasta = int(cfg["anio_desde"]), int(cfg["anio_hasta"])
        if not (1980 <= anio_desde <= 2100 and 1980 <= anio_hasta <= 2100):
            self._json({"error": "El rango de años no es válido."}, 400)
            return
        meses = [m.strip().zfill(2) for m in str(cfg.get("meses") or "12").split(",") if m.strip()]
        if not meses or any(m not in ("03", "06", "09", "12") for m in meses):
            self._json({"error": "Los períodos de los EEFF no son válidos."}, 400)
            return

        anios = abs(anio_hasta - anio_desde) + 1
        consultas = 0
        if "memorias" in tipos:
            consultas += len(entidades) * anios
        if "eeff" in tipos:
            consultas += len(entidades) * anios * len(meses)
        if consultas > MAX_CONSULTAS:
            self._json({"error": f"La consulta requiere {consultas} consultas a la CMF y el "
                                 f"máximo por vez es {MAX_CONSULTAS}. Divídela en partes "
                                 f"(menos entidades o menos años)."}, 400)
            return

        try:
            pausa = max(PAUSA_MINIMA, float(cfg.get("sleep") or 1.5))
        except ValueError:
            pausa = 1.5

        ident = secrets.token_urlsafe(18)
        limpio = {
            "tipos": tipos,
            "entidades": entidades,
            "anio_desde": anio_desde,
            "anio_hasta": anio_hasta,
            "meses": ",".join(meses),
            "tipo_balance": "I" if cfg.get("tipo_balance") == "I" else "C",
            "tipo_norma": cfg.get("tipo_norma") if cfg.get("tipo_norma") in ("IFRS", "NCH") else "AUTO",
            "sleep": pausa,
            # La carpeta la decide el servidor, nunca el navegador.
            "salida": str(BASE / ident / "Descargas_CMF"),
        }

        trabajo = app.Trabajo()
        with CANDADO:
            if _activos() >= MAX_TRABAJOS:
                self._json({"error": "El servidor está atendiendo el máximo de consultas "
                                     "simultáneas. Intenta de nuevo en unos minutos."}, 429)
                return
            trabajo.corriendo = True
            trabajo.inicio = time.time()
            TRABAJOS[ident] = trabajo
        threading.Thread(target=_correr, args=(trabajo, limpio), daemon=True).start()
        self._json({"ok": True, "id": ident, "entidades": len(entidades)})

    def _enviar_zip(self, ident: str):
        t = self._trabajo(ident)
        carpeta = BASE / ident / "Descargas_CMF"
        if t is None or not carpeta.is_dir():
            self._json({"error": "Los archivos de esta consulta ya no están disponibles."}, 404)
            return
        if t.corriendo:
            self._json({"error": "La consulta todavía está en curso."}, 409)
            return

        # El ZIP se arma en disco (no en memoria) y se envía por partes. Sin
        # compresión: los PDF ya vienen comprimidos.
        destino = BASE / ident / "Descargas_CMF.zip"
        with t.lock:
            if not destino.exists():
                parcial = destino.with_suffix(".parcial")
                with zipfile.ZipFile(parcial, "w", zipfile.ZIP_STORED) as z:
                    for archivo in sorted(carpeta.rglob("*")):
                        if archivo.is_file():
                            z.write(archivo, Path("Descargas_CMF") / archivo.relative_to(carpeta))
                parcial.replace(destino)

        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(destino.stat().st_size))
        self.send_header("Content-Disposition", 'attachment; filename="Descargas_CMF.zip"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(destino, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 256 * 1024)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main() -> None:
    shutil.rmtree(BASE, ignore_errors=True)  # restos de una ejecución anterior
    BASE.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_aseo, daemon=True).start()

    servidor = ThreadingHTTPServer(("0.0.0.0", PUERTO), Handler)
    servidor.daemon_threads = True
    print(f"Descargador CMF (web) escuchando en el puerto {PUERTO}. "
          f"Clave de acceso: {'activada' if CLAVE else 'NO definida'}.", flush=True)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando...")


if __name__ == "__main__":
    main()
