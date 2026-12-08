#!/usr/bin/env python3
"""BuscaTorrent ES — metabuscador de torrents en español.

Sin dependencias: solo la librería estándar de Python 3.
Uso:  python3 server.py [puerto]   ->  http://localhost:8765
"""
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import remote

ROOT = Path(__file__).parent
UA = "Mozilla/5.0 (X11; Linux x86_64) BuscaTorrentES/1.0"
TIMEOUT = 10
TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
]

# ---------------------------------------------------------------- idioma ---
RE_LATINO = re.compile(r"\b(latino|latam|espa[ñn]ol\s+latino|audio\s+latino)\b", re.I)
RE_CAST = re.compile(r"\b(castellano|cast|esp(?:a[ñn]a)?|spain|es-es|spa)\b", re.I)
RE_GENERIC = re.compile(r"\b(espa[ñn]ol|spanish|subs?\s*esp|vose|sub(?:titulado)?s?\s+(?:en\s+)?espa[ñn]ol)\b", re.I)
RE_SUBS = re.compile(r"\b(vose|subs?\s*esp|subtitulad[oa]s?|sub\s*espa[ñn]ol|spanish\s+subs?|subs?\s+only)\b", re.I)


def detect_lang(title: str):
    """Devuelve (etiqueta, puntuación) o (None, 0) si no parece en español."""
    t = title.replace(".", " ").replace("_", " ")
    if RE_LATINO.search(t):
        return "latino", 3
    if RE_CAST.search(t):
        return "castellano", 3
    if RE_SUBS.search(t):
        return "subtitulado", 1
    if RE_GENERIC.search(t):
        return "español", 2
    return None, 0


RE_QUALITY = [
    ("4K", re.compile(r"\b(2160p|4k|uhd)\b", re.I)),
    ("1080p", re.compile(r"\b1080p?\b", re.I)),
    ("720p", re.compile(r"\b720p?\b", re.I)),
    ("SD", re.compile(r"\b(480p|dvdrip|xvid|hdrip|webrip|screener|ts)\b", re.I)),
]


def detect_quality(title: str):
    for name, rx in RE_QUALITY:
        if rx.search(title):
            return name
    return None


def magnet(info_hash: str, name: str):
    tr = "".join("&tr=" + urllib.parse.quote(t, safe="") for t in TRACKERS)
    return f"magnet:?xt=urn:btih:{info_hash}&dn={urllib.parse.quote(name)}{tr}"


def http_get(url, data=None, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def item(name, ih, size, seeders, leechers, added, source, category="", url=""):
    return {
        "name": html.unescape(name or "").strip(),
        "hash": ih.lower(),
        "size": int(size or 0),
        "seeders": int(seeders or 0),
        "leechers": int(leechers or 0),
        "added": int(added or 0),
        "source": source,
        "category": category,
        "url": url,
    }


# --------------------------------------------------------------- fuentes ---
TPB_CATS = {"1": "Audio", "2": "Vídeo", "3": "Apps", "4": "Juegos", "5": "XXX", "6": "Otros"}
TPB_SUB = {"201": "Películas", "202": "Películas DVDR", "205": "Series", "207": "Películas HD",
           "208": "Series HD", "211": "Películas 4K", "212": "Series 4K", "101": "Música",
           "401": "Juegos PC", "601": "E-books"}


def src_tpb(q):
    data = json.loads(http_get("https://apibay.org/q.php?q=" + urllib.parse.quote(q)))
    out = []
    for d in data:
        if d.get("id") == "0" or d.get("info_hash", "").strip("0") == "":
            continue
        c = d.get("category", "")
        out.append(item(d["name"], d["info_hash"], d["size"], d["seeders"], d["leechers"],
                        d["added"], "The Pirate Bay",
                        TPB_SUB.get(c, TPB_CATS.get(c[:1], "")),
                        f"https://thepiratebay.org/description.php?id={d['id']}"))
    return out


def src_tcsv(q):
    data = json.loads(http_get("https://torrents-csv.com/service/search?size=50&q=" + urllib.parse.quote(q)))
    return [item(d["name"], d["infohash"], d["size_bytes"], d["seeders"], d["leechers"],
                 d["created_unix"], "Torrents-CSV") for d in data.get("torrents", [])]


def src_knaben(q):
    body = json.dumps({"search_type": "100%", "search_field": "title", "query": q,
                       "order_by": "seeders", "order_direction": "desc", "size": 100,
                       "hide_unsafe": True, "hide_xxx": True}).encode()
    data = json.loads(http_get("https://api.knaben.org/v1", data=body,
                               headers={"Content-Type": "application/json"}))
    out = []
    for d in data.get("hits", []):
        if not d.get("hash"):
            continue
        added = 0
        if d.get("date"):
            try:
                added = int(time.mktime(time.strptime(d["date"][:19], "%Y-%m-%dT%H:%M:%S")))
            except ValueError:
                pass
        out.append(item(d["title"], d["hash"], d.get("bytes"), d.get("seeders"), d.get("peers"),
                        added, "Knaben · " + (d.get("tracker") or "?"), d.get("category", ""),
                        d.get("details") or ""))
    return out


def _parse_size(s):
    m = re.match(r"([\d.]+)\s*(\w+)", s or "")
    if not m:
        return 0
    mult = {"B": 1, "KIB": 1024, "MIB": 1024**2, "GIB": 1024**3, "TIB": 1024**4}
    return int(float(m.group(1)) * mult.get(m.group(2).upper(), 1))


def src_nyaa(q):
    root = ET.fromstring(http_get("https://nyaa.si/?page=rss&q=" + urllib.parse.quote(q)))
    ns = {"nyaa": "https://nyaa.si/xmlns/nyaa"}
    out = []
    for it in root.iter("item"):
        g = lambda k: it.findtext(k, default="", namespaces=ns)
        try:
            added = int(time.mktime(time.strptime(g("pubDate")[:25], "%a, %d %b %Y %H:%M:%S")))
        except ValueError:
            added = 0
        out.append(item(g("title"), g("nyaa:infoHash"), _parse_size(g("nyaa:size")),
                        g("nyaa:seeders"), g("nyaa:leechers"), added, "Nyaa (anime)",
                        g("nyaa:category"), g("guid")))
    return out


SOURCES = {"tpb": src_tpb, "tcsv": src_tcsv, "knaben": src_knaben, "nyaa": src_nyaa}
LANG_SUFFIXES = ["", "castellano", "español", "spanish", "latino"]

_cache = {}
CACHE_TTL = 600


def search(q, sources, strict=True):
    key = (q.lower(), tuple(sorted(sources)), strict)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]

    jobs = []
    for s in sources:
        for suf in LANG_SUFFIXES:
            jobs.append((s, f"{q} {suf}".strip()))

    results, errors = {}, {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(SOURCES[s], query): (s, query) for s, query in jobs}
        for f in as_completed(futs):
            s, query = futs[f]
            try:
                for r in f.result():
                    lang, score = detect_lang(r["name"])
                    if strict and not lang:
                        continue
                    r["lang"] = lang or "desconocido"
                    r["quality"] = detect_quality(r["name"])
                    r["magnet"] = magnet(r["hash"], r["name"])
                    prev = results.get(r["hash"])
                    if not prev or r["seeders"] > prev["seeders"]:
                        results[r["hash"]] = r
            except Exception as e:  # noqa: BLE001
                errors.setdefault(s, f"{type(e).__name__}: {e}"[:200])

    data = {"results": sorted(results.values(), key=lambda r: r["seeders"], reverse=True),
            "errors": errors}
    _cache[key] = (time.time(), data)
    return data


# ---------------------------------------------------------------- server ---
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _safe(self):
        """Solo peticiones de la propia app (evita que webs externas usen la API local)."""
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost") and self.headers.get("X-BT") == "1"

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if not self._safe():
            return self._json({"error": "prohibido"}, 403)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            if u.path == "/api/config":
                return self._json(remote.update_config(body))
            if u.path == "/api/qbit/test":
                remote.qbit.reset()
                return self._json(remote.qbit.info())
            if u.path == "/api/qbit/add":
                cat = remote.add_torrent(body["magnet"], body.get("name", ""), body.get("category", "auto"))
                return self._json({"ok": True, "category": cat})
            if u.path == "/api/qbit/action":
                remote.qbit.action(body["hash"], body["action"], bool(body.get("deleteFiles")))
                return self._json({"ok": True})
            if u.path == "/api/jellyfin/test":
                return self._json(remote.jellyfin_test())
            if u.path == "/api/jellyfin/scan":
                remote.jellyfin_scan()
                return self._json({"ok": True})
        except remote.QbitError as e:
            return self._json({"error": str(e)}, 502)
        except (KeyError, ValueError) as e:
            return self._json({"error": f"petición inválida: {e}"}, 400)
        self._json({"error": "no existe"}, 404)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path.startswith("/api/") and u.path != "/api/search" and not self._safe():
            return self._json({"error": "prohibido"}, 403)
        try:
            if u.path == "/api/config":
                return self._json(remote.public_config())
            if u.path == "/api/qbit/torrents":
                return self._json(remote.qbit.torrents())
            if u.path == "/api/qbit/categories":
                return self._json(remote.qbit.categories())
        except remote.QbitError as e:
            return self._json({"error": str(e)}, 502)
        if u.path == "/api/search":
            p = urllib.parse.parse_qs(u.query)
            q = (p.get("q", [""])[0]).strip()
            if not q:
                return self._send(400, b'{"error":"falta q"}', "application/json")
            srcs = [s for s in p.get("sources", [",".join(SOURCES)])[0].split(",") if s in SOURCES]
            strict = p.get("strict", ["1"])[0] != "0"
            data = search(q, srcs or list(SOURCES), strict)
            return self._send(200, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if u.path in ("/", "/index.html"):
            return self._send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        self._send(404, b"404", "text/plain")


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    remote.start_watcher()
    print(f"🔎 BuscaTorrent ES en http://localhost:{port}  (Ctrl+C para salir)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
