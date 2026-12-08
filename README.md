# BuscaTorrent ES

Aplicación de escritorio (Linux AppImage / Web) para **buscar contenido en español** de forma concurrente y **gestionar descargas remotas en un Homelab** (Raspberry Pi / Docker con **qBittorrent** y **Jellyfin**).

## Arquitectura

```mermaid
flowchart LR
  UI["App de Escritorio<br/>Electron + HTML/JS"] -->|"HTTP local (127.0.0.1)<br/>Cabecera CSRF X-BT"| PY["Backend Python 3<br/>server.py + remote.py"]
  PY -->|"ThreadPoolExecutor<br/>APIs públicas"| SRC["Fuentes P2P<br/>TPB · Knaben · Torrents-CSV · Nyaa"]
  PY -->|"WebUI API v2<br/>Cookies + Categorías"| QB["qBittorrent (Docker)<br/>Raspberry Pi :8080"]
  PY -->|"Watcher en segundo plano<br/>POST /Library/Refresh"| JF["Jellyfin<br/>Raspberry Pi :8096"]
```

## Características técnicas

- **Backend Python sin dependencias externas:** servidor HTTP multihilo (`ThreadingHTTPServer`) usando únicamente la librería estándar de Python 3 (`urllib`, `concurrent.futures`, `http.cookiejar`, `xml.etree`).
- **Agregación concurrente y caché:** consulta múltiples índices en paralelo (`ThreadPoolExecutor`), normaliza tamaños/fechas, elimina duplicados por *info-hash* y cachea resultados en memoria.
- **Clasificación heurística por expresiones regulares:** detección automática de variante de idioma (*Castellano*, *Latino*, *Español*, *Subtitulado*) y calidad (*4K*, *1080p*, *720p*, *SD*).
- **Integración con qBittorrent WebUI API v2:**
  - Autenticación por cookies con protección anti-bloqueo ante credenciales incorrectas.
  - Asignación automática de categoría/carpeta (*películas* vs. *series*) según el título.
  - Panel de descargas en tiempo real (progreso, velocidad, ETA, pausar/reanudar/eliminar).
  - Compatibilidad con endpoints de qBittorrent 4.x y 5.x.
- **Automatización con Jellyfin:** hilo vigilante (*daemon*) que detecta descargas completadas y dispara el reescaneo de biblioteca mediante la API REST de Jellyfin.
- **Seguridad local:** enlace exclusivo a `127.0.0.1`, validación CSRF mediante cabecera personalizada (`X-BT`), y almacenamiento de credenciales en `~/.config/buscatorrent-es/config.json` con permisos `0600`.
- **Empaquetado de escritorio:** Electron con `contextIsolation`, `sandbox: true` y generación de `.AppImage` portátil.

## Uso rápido

### Modo web (solo Python 3)
```bash
python3 server.py        # http://localhost:8765
python3 server.py 9000   # puerto personalizado
```

### Modo escritorio (Electron / AppImage)
```bash
cd desktop
npm install
npm start       # ejecutar en desarrollo
npm run dist    # generar AppImage en desktop/dist/
```

En **⚙ Ajustes** puedes configurar la URL de tu servidor qBittorrent (por ejemplo `http://raspberrypi.local:8080`) y la clave API de Jellyfin (`:8096`).

## Estructura del proyecto

```
├── server.py          # Servidor HTTP, metabuscador concurrente y caché
├── remote.py          # Cliente qBittorrent API v2, Jellyfin API y vigilante
├── index.html         # Interfaz SPA (sin frameworks externos)
└── desktop/
    ├── main.js        # Proceso principal Electron (arranque del backend + ventana)
    ├── package.json   # Configuración de electron-builder (AppImage)
    └── icon.svg/png   # Icono de la aplicación
```

## Aviso legal

Proyecto desarrollado con fines educativos y de automatización de servidores domésticos (*homelab*). La aplicación no aloja ni distribuye archivos; úsala únicamente para contenido libre, de dominio público o del que poseas derechos.
