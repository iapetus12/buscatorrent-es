"""Integración con la Raspberry Pi: qBittorrent (WebUI API v2) + Jellyfin.

- Configuración en ~/.config/buscatorrent-es/config.json (permisos 600).
- Los torrents añadidos desde la app llevan la etiqueta "buscatorrent".
- Un hilo vigila las descargas terminadas y pide a Jellyfin que reescanee la biblioteca.
"""
import http.cookiejar
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TAG = "buscatorrent"
CONFIG_PATH = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "buscatorrent-es" / "config.json"
DEFAULTS = {
    "qbit_url": "http://raspberrypi.local:8080",
    "qbit_user": "admin",
    "qbit_pass": "",
    "default_category": "auto",
    "jellyfin_url": "http://raspberrypi.local:8096",
    "jellyfin_key": "",
    "jellyfin_autoscan": True,
    "notified": [],
}
SECRET_KEYS = ("qbit_pass", "jellyfin_key")

_lock = threading.RLock()


# ------------------------------------------------------------- config ---
def load_config():
    with _lock:
        cfg = dict(DEFAULTS)
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        return cfg


def save_config(cfg):
    with _lock:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
        os.chmod(tmp, 0o600)
        tmp.replace(CONFIG_PATH)


def public_config():
    cfg = load_config()
    out = {k: v for k, v in cfg.items() if k not in SECRET_KEYS and k != "notified"}
    for k in SECRET_KEYS:
        out["has_" + k] = bool(cfg.get(k))
    return out


def update_config(new):
    cfg = load_config()
    for k in DEFAULTS:
        if k == "notified" or k not in new:
            continue
        v = new[k]
        if k in SECRET_KEYS and v in (None, ""):  # vacío = no cambiar
            continue
        if k.endswith("_url") and isinstance(v, str):
            v = v.strip().rstrip("/")
            if v and not v.startswith("http"):
                v = "http://" + v
        cfg[k] = v
    save_config(cfg)
    qbit.reset()
    return public_config()


# --------------------------------------------------------- qBittorrent ---
class QbitError(Exception):
    pass


class Qbit:
    def __init__(self):
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))
        self._logged = False
        self._bad = None

    def reset(self):
        with _lock:
            self._jar.clear()
            self._logged = False
            self._bad = None

    def _raw(self, method, path, data=None, timeout=8):
        base = load_config()["qbit_url"]
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(base + path, data=body, method=method, headers={
            "Referer": base, "Origin": base, "User-Agent": "BuscaTorrentES/1.0"})
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as e:
            raise QbitError(f"No se puede conectar con qBittorrent en {base} ({getattr(e, 'reason', e)})")

    def login(self):
        cfg = load_config()
        sig = (cfg["qbit_url"], cfg["qbit_user"], cfg["qbit_pass"])
        if self._bad == sig:  # no reintentar credenciales malas (evita baneo de IP)
            raise QbitError("Usuario o contraseña de qBittorrent incorrectos.")
        code, txt = self._raw("POST", "/api/v2/auth/login",
                              {"username": cfg["qbit_user"], "password": cfg["qbit_pass"]})
        if code == 403:
            raise QbitError("qBittorrent ha bloqueado esta IP por demasiados intentos fallidos. Espera un rato.")
        if code != 200 or txt.strip() == "Fails.":
            self._bad = sig
            raise QbitError("Usuario o contraseña de qBittorrent incorrectos.")
        self._logged = True

    def call(self, method, path, data=None):
        with _lock:
            if not self._logged:
                # ¿quizá la Pi permite acceso sin login desde la LAN?
                code, txt = self._raw(method, path, data)
                if code != 403:
                    self._logged = True
                    return self._check(code, txt)
                self.login()
            code, txt = self._raw(method, path, data)
            if code == 403:  # sesión caducada
                self.login()
                code, txt = self._raw(method, path, data)
            return self._check(code, txt)

    @staticmethod
    def _check(code, txt):
        if code >= 400:
            raise QbitError(f"qBittorrent respondió {code}: {txt[:150]}")
        return txt

    def json(self, path, data=None, method="GET"):
        return json.loads(self.call(method, path, data) or "null")

    # --- operaciones ---
    def info(self):
        return {"version": self.call("GET", "/api/v2/app/version").strip(),
                "categories": self.categories()}

    def categories(self):
        cats = self.json("/api/v2/torrents/categories") or {}
        return [{"name": k, "savePath": v.get("savePath", "")} for k, v in sorted(cats.items())]

    def add(self, magnet, category=""):
        data = {"urls": magnet, "tags": TAG}
        if category:
            data["category"] = category
        txt = self.call("POST", "/api/v2/torrents/add", data)
        if txt.strip() == "Fails.":
            raise QbitError("qBittorrent rechazó el torrent (¿ya estaba añadido?).")

    def torrents(self, only_tag=True):
        q = "?sort=added_on&reverse=true" + (f"&tag={TAG}" if only_tag else "")
        keys = ("hash", "name", "progress", "dlspeed", "upspeed", "eta", "state", "size",
                "num_seeds", "num_leechs", "category", "added_on", "completion_on", "save_path")
        return [{k: t.get(k) for k in keys} for t in (self.json("/api/v2/torrents/info" + q) or [])]

    def action(self, hashes, action, delete_files=False):
        h = {"hashes": hashes}
        if action == "delete":
            h["deleteFiles"] = "true" if delete_files else "false"
            return self.call("POST", "/api/v2/torrents/delete", h)
        new, old = {"pause": ("stop", "pause"), "resume": ("start", "resume")}[action]
        try:  # qBittorrent 5.x
            return self.call("POST", f"/api/v2/torrents/{new}", h)
        except QbitError as e:
            if "404" not in str(e):
                raise
            return self.call("POST", f"/api/v2/torrents/{old}", h)  # qBittorrent 4.x


qbit = Qbit()

RE_SERIES = re.compile(r"\b(s\d{1,2}e\d{1,3}|s\d{1,2}\b|\d{1,2}x\d{2}|temporada|temp\.?\s*\d|season|cap(?:itulo|\.)?\s*\d|serie|episod)", re.I)
RE_CAT_SERIES = re.compile(r"serie|tv|show", re.I)
RE_CAT_MOVIES = re.compile(r"pel[ií]|movie|film|cine", re.I)


def guess_category(name, categories):
    """Elige categoría de qBittorrent según el título (serie vs película)."""
    names = [c["name"] for c in categories]
    want = RE_CAT_SERIES if RE_SERIES.search(name.replace(".", " ")) else RE_CAT_MOVIES
    return next((n for n in names if want.search(n)), "")


def add_torrent(magnet, name="", category="auto"):
    cfg = load_config()
    if category in (None, "", "auto"):
        category = cfg.get("default_category", "auto")
    if category == "auto":
        try:
            category = guess_category(name, qbit.categories())
        except QbitError:
            category = ""
    qbit.add(magnet, category)
    return category


# ------------------------------------------------------------- Jellyfin ---
def jellyfin(method, path, timeout=8):
    cfg = load_config()
    if not cfg.get("jellyfin_url"):
        raise QbitError("Jellyfin no configurado")
    req = urllib.request.Request(cfg["jellyfin_url"] + path, method=method, data=b"" if method == "POST" else None,
                                 headers={"Authorization": f'MediaBrowser Client="BuscaTorrentES", Device="PC", DeviceId="buscatorrent-es", Version="1.0", Token="{cfg.get("jellyfin_key", "")}"'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            txt = r.read().decode()
            return json.loads(txt) if txt.strip() else None
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise QbitError("Clave API de Jellyfin incorrecta.")
        raise QbitError(f"Jellyfin respondió {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise QbitError(f"No se puede conectar con Jellyfin ({getattr(e, 'reason', e)})")


def jellyfin_test():
    pub = jellyfin("GET", "/System/Info/Public")
    jellyfin("GET", "/Library/VirtualFolders")  # requiere clave válida
    return {"server": pub.get("ServerName"), "version": pub.get("Version")}


def jellyfin_scan():
    jellyfin("POST", "/Library/Refresh")


# -------------------------------------------------------------- vigilante ---
def _watch_loop(interval=60):
    primed = False  # la 1ª pasada correcta solo memoriza lo ya terminado
    while True:
        try:
            cfg = load_config()
            done = {t["hash"] for t in qbit.torrents() if (t.get("progress") or 0) >= 1}
            seen = set(cfg.get("notified", []))
            new = done - seen
            if new and primed and cfg.get("jellyfin_autoscan") and cfg.get("jellyfin_key"):
                jellyfin_scan()
                print(f"📺 {len(new)} descarga(s) terminada(s) → Jellyfin reescaneando")
            if new:
                cfg = load_config()
                cfg["notified"] = sorted(done | seen)[-500:]
                save_config(cfg)
            primed = True
        except Exception:  # noqa: BLE001  (Pi apagada, sin credenciales…)
            pass
        time.sleep(interval)


def start_watcher():
    threading.Thread(target=_watch_loop, daemon=True, name="jellyfin-watcher").start()
