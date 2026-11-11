# Descargador CMF

Interfaz web para descargar **Memorias Anuales** y **Estados Financieros** (con
Análisis Razonado) desde el sitio público de la Comisión para el Mercado
Financiero de Chile.

Corre localmente en el computador de cada persona: se abre el navegador, se
llena un formulario y los archivos quedan en una carpeta del propio equipo.
No hay servidor central ni datos que salgan a otro lado.

---

## Cómo usarlo

### Windows — con el ejecutable (lo más simple para repartir)
Si alguien ya generó `DescargadorCMF.exe` (ver *Generar el ejecutable* más abajo),
basta con copiar ese único archivo y hacerle doble clic. No necesita Python ni
instalar nada.

### Windows — desde el código
1. Instalar Python 3 desde [python.org](https://www.python.org/downloads/)
   marcando la casilla **"Add Python to PATH"**.
2. Doble clic en **`iniciar.bat`**.

### macOS / Linux
1. Doble clic en **`iniciar.command`** (en macOS, la primera vez puede pedir
   clic derecho → Abrir).
2. Si no abre, en la terminal: `bash iniciar.sh`

En ambos casos se instalan las dependencias solas la primera vez y se abre el
navegador en `http://127.0.0.1:8765`. Para cerrar, `Ctrl+C` en la ventana negra.

---

## Generar el ejecutable (una sola vez)

En un computador con **Windows** y Python instalado:

1. Doble clic en **`build_exe.bat`**.
2. Esperar 2 a 4 minutos.
3. El resultado queda en **`dist\DescargadorCMF.exe`** — un solo archivo de unos
   15-20 MB que se puede copiar por correo, Drive o carpeta compartida.

El `.exe` tiene que generarse en Windows: PyInstaller no compila para otro sistema
operativo distinto del que lo ejecuta. Una vez generado, funciona en cualquier
Windows sin Python.

Al abrirlo aparece una ventana negra (el servidor) y se abre el navegador con el
formulario. Cerrar la ventana negra cierra la aplicación.

### El aviso de SmartScreen

La primera vez, Windows muestra *"Windows protegió su PC — aplicación
desconocida"*. Es esperable: el ejecutable no está firmado digitalmente.

**Cómo abrirlo:** clic en **Más información** → **Ejecutar de todas formas**.
Windows lo recuerda para ese archivo en ese equipo, así que el aviso aparece una
sola vez por persona y por versión.

Si el archivo se bajó de OneDrive, Drive o correo, conviene además hacer
clic derecho sobre el `.exe` → **Propiedades** → marcar **Desbloquear** → Aceptar.
Eso quita la marca de "archivo descargado de internet" y evita avisos adicionales.

Firmar digitalmente el ejecutable **no** resuelve esto de inmediato: desde 2024,
Microsoft hace que los archivos firmados pasen igual por el proceso de reputación,
que requiere semanas y cientos de instalaciones para acumularse. Para una
herramienta interna de un equipo pequeño esa reputación no se va a acumular nunca,
así que comprar un certificado no tiene sentido en este caso.

---

## El formulario

| Sección | Qué hace |
|---|---|
| **1 · Qué descargar** | Memorias, Estados Financieros, o ambos en la misma corrida. |
| **2 · Entidades** | Búsqueda por nombre ("aguas andinas" entrega el RUT), RUTs escritos a mano (acepta `76.123.456-7`) o un CSV con varias empresas. |
| **3 · Período** | Rango de años. Para EEFF además: trimestres, balance consolidado/individual y norma contable. |
| **4 · Dónde guardar** | Carpeta donde quedan los PDF y la pausa entre consultas. El botón **Examinar…** abre el selector de carpetas de Windows/Mac. |

El botón de acción queda fijo al pie de la ventana, con el resumen de lo que se
va a consultar al lado ("2 entidades por 11 años: 44 consultas, unos 2 minutos").

Mientras corre se ve el log en vivo y una barra de progreso, y se puede detener.
Al terminar aparece una tabla filtrable con todo lo descargado, más los botones
**Descargar todo en ZIP** y **Abrir carpeta**.

> El botón *Examinar…* usa `tkinter`, que viene incluido en el Python de
> python.org para Windows y en el de macOS. En Linux puede faltar
> (`sudo apt install python3-tk`); si no está, el botón simplemente no aparece y
> la ruta se escribe a mano.

### Buscar por nombre
El campo **Buscar por nombre** consulta el listado público de entidades de la
CMF (vigentes y no vigentes) para el registro elegido. Ignora mayúsculas y
tildes, acepta palabras incompletas y tolera errores menores de tipeo. Al
elegir una entidad, su RUT se agrega a la lista. Si una entidad no aparece,
puede pertenecer al otro registro: basta cambiarlo en el selector.

### Tipo de registro
Los tres códigos (`tipoentidad`, `mercado`, `vig`) van juntos. Vienen dos
combinaciones ya cargadas:

- **Emisores de valores de oferta pública** → `RVEMI` / `V` / `NV`
- **Entidades informantes Ley 20.382** → `RGEIN` / `O` / `VI`

Para otros registros (bancos, seguros, fondos), elegir *Otro* y copiar los tres
valores desde la URL de la ficha de cualquier entidad de ese registro en
cmfchile.cl.

### CSV de entidades
Columnas: `rut,nombre,tipoentidad,mercado,vig` — solo `rut` es obligatoria; el
resto se completa con lo elegido en el formulario. Ver `ejemplo_emisores.csv`.

---

## Dónde quedan los archivos

Por defecto en `Descargas_CMF` dentro de la carpeta personal del usuario.

```
Descargas_CMF/
├── 99511240_EMPRESA_SA/
│   ├── 2020_Memoria_Anual.pdf          ← memorias: todas juntas, año en el nombre
│   ├── 2021_Memoria_Anual.pdf
│   └── 2021/                           ← EEFF: subcarpeta por año
│       ├── 202112_C_IFRS_EEFF.pdf
│       └── 202112_C_IFRS_Analisis_Razonado.pdf
├── manifiesto_descargas_memorias.csv
└── manifiesto_descargas.csv
```

Los manifiestos CSV registran qué se descargó, qué no existía y qué falló.

---

## Notas

- **"Sin información" es normal.** La CMF no publica todos los documentos para
  todos los años ni todas las entidades.
- **La pausa entre consultas es a propósito.** Bajarla mucho carga
  innecesariamente el servidor del regulador. 1,5 segundos es un buen valor.
- **Norma contable automática:** para EEFF anteriores a ~2009 el sitio solo
  responde bajo Norma Chilena. La opción *Automático* intenta IFRS y, si no hay
  resultados, reintenta con NCH (los scripts por línea de comandos no hacían
  este reintento por defecto).
- **Si el sitio de la CMF cambia**, puede dejar de encontrar enlaces. Los dos
  scripts `descargar_*.py` siguen siendo la fuente de la lógica de scraping y
  se pueden corregir ahí sin tocar la interfaz.

---

## Archivos

| Archivo | Rol |
|---|---|
| `app.py` | Servidor local + orquestación. Solo librería estándar. |
| `interfaz.html` | El formulario. |
| `descargar_memorias_cmf.py` | Script original de memorias (sin modificar). |
| `descargar_eeff_cmf.py` | Script original de EEFF (sin modificar). |
| `buscador_cmf.py` | Buscador de entidades por nombre (entrega el RUT). |
| `app_web.py` / `interfaz_web.html` / `render.yaml` | Versión web; ver `GUIA_WEB.md`. |
| `iniciar.bat` / `iniciar.command` / `iniciar.sh` | Lanzadores desde el código. |
| `build_exe.bat` + `DescargadorCMF.spec` | Generan el ejecutable de Windows. |
| `icono.ico` | Icono del ejecutable. |
| `requirements.txt` | `requests` y `beautifulsoup4`. |
| `ejemplo_emisores.csv` | Plantilla de CSV. |

Ambos scripts se siguen pudiendo usar por línea de comandos exactamente igual
que antes.
