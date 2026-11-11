# Descargador CMF — publicación como aplicación web

La versión web permite usar el Descargador desde un enlace, sin instalar nada.
GitHub Pages solo sirve páginas estáticas y no puede ejecutar Python, de modo
que el esquema tiene tres piezas:

| Pieza | Dónde vive | Rol |
|---|---|---|
| Código | Repositorio de GitHub | Fuente desde la que se despliega. |
| Aplicación | Render (u otro servicio que ejecute Python) | Corre `app_web.py`. |
| Enlace | Su sitio en GitHub Pages | Un botón o enlace a la dirección de la aplicación. |

La versión local (`app.py`, `interfaz.html`, el `.exe`) no se modificó y sigue
funcionando igual.

## Archivos de la versión web

| Archivo | Rol |
|---|---|
| `app_web.py` | Servidor web. Reutiliza la lógica de `app.py` y de los scripts. |
| `interfaz_web.html` | El formulario, sin selector de carpetas y con clave de acceso. |
| `buscador_cmf.py` | Buscador de entidades por nombre: entrega el RUT a partir del listado público de la CMF. |
| `render.yaml` | Configuración de despliegue que Render lee sola. |
| `.gitignore` | Excluye `build/` y `dist/` del repositorio. |

## Diferencias con la versión local

- Cada consulta es independiente: varias personas pueden usarla a la vez
  (máximo 3 consultas simultáneas).
- Los archivos se guardan temporalmente en el servidor, se bajan con
  **Descargar todo en ZIP** y se eliminan a las 2 horas.
- Máximo de 300 consultas a la CMF por vez y 1.500 MB por consulta. Para
  pedidos mayores hay que dividir la consulta.
- Si se define la variable `CLAVE_ACCESO`, la página pide esa clave.

Los límites se ajustan con variables de entorno (ver el encabezado de
`app_web.py`).

## Pasos para publicar

### 1. Subir el código a GitHub

Crear en github.com un repositorio nuevo y vacío (se sugiere **privado**), por
ejemplo `descargador-cmf`. Luego, en esta carpeta:

```bash
git init -b main
git add .
git commit -m "Descargador CMF: version web"
git remote add origin https://github.com/USUARIO/descargador-cmf.git
git push -u origin main
```

### 2. Crear el servicio en Render

1. Crear una cuenta en https://render.com e iniciar sesión con GitHub.
2. **New +** → **Blueprint** → elegir el repositorio `descargador-cmf`.
3. Render lee `render.yaml` y pide el valor de `CLAVE_ACCESO`: escribir ahí la
   clave que se compartirá con el equipo.
4. **Apply**. Al terminar, Render entrega una dirección del tipo
   `https://descargador-cmf.onrender.com`.

Cada `git push` posterior vuelve a desplegar la aplicación.

### 3. Enlazar desde el sitio en GitHub Pages

Agregar en la página un enlace a la dirección de Render:

```html
<a href="https://descargador-cmf.onrender.com" target="_blank" rel="noopener">Descargador CMF</a>
```

Conviene enlazar y no incrustar la aplicación en un `<iframe>`: la sesión de la
clave usa una cookie que el navegador no envía dentro de un marco de otro sitio.

## Puntos por verificar después de publicar

- **Acceso a cmfchile.cl desde el servidor [POR VERIFICAR].** Render no tiene
  centros de datos en Chile. No se ha comprobado que el sitio de la CMF
  responda a consultas hechas desde esos servidores. La primera prueba tras
  publicar debe ser una consulta pequeña (un RUT, un año). Si falla, la
  alternativa es un servidor ubicado en Chile.
- **Condiciones del plan gratuito de Render [POR VERIFICAR en su documentación
  vigente].** Según se recuerda, el servicio se suspende tras unos 15 minutos
  sin uso y demora cerca de un minuto en volver a responder; el disco es
  temporal y la memoria, limitada. Si el servicio se reinicia durante una
  consulta, esa consulta se pierde y hay que iniciarla de nuevo.

## Probar en este computador

```bash
py app_web.py
```

Luego abrir http://127.0.0.1:8765. Sin `CLAVE_ACCESO` definida no pide clave.
