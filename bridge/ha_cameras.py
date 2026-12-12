"""Telecamere prese da Home Assistant (es. Canary) -> go2rtc.

Usa il collegamento a Home Assistant gia' salvato nel file .env (HA_URL, HA_TOKEN).
Prende le telecamere di Home Assistant il cui nome contiene una delle parole di
HA_CAMERAS (es. "canary") e le aggiunge alla griglia come "<Prefisso>_<nome>".
- GET /snap/<stream>  ultima foto (per la griglia)
- GET /ha/<entita'>    diretta MJPEG da Home Assistant (solo dal server stesso)
"""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HA_URL = os.environ.get("HA_URL", "").rstrip("/")
HA_TOKEN = os.environ.get("HA_TOKEN", "").strip()
# parole da cercare, separate da virgola; "parola=NomeStream" sceglie anche il nome nella griglia
ITEMS = [w.strip() for w in os.environ.get("HA_CAMERAS", "canary").split(",") if w.strip()]
WORDS = [w.split("=")[0].strip().lower() for w in ITEMS]
NAMES = {w.split("=")[0].strip().lower(): w.split("=", 1)[1].strip() for w in ITEMS if "=" in w}
GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
PORT = int(os.environ.get("HA_BRIDGE_PORT", "8096"))
cams = {}            # nome stream -> entita' Home Assistant


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def ha(path, timeout=15):
    req = urllib.request.Request(HA_URL + path, headers={"Authorization": "Bearer " + HA_TOKEN})
    return urllib.request.urlopen(req, timeout=timeout)


def stream_name(entity, friendly):
    word = next((w for w in WORDS if w in (entity + " " + friendly).lower()), "ha")
    if word in NAMES:
        return NAMES[word]
    clean = re.sub(r"[^A-Za-z0-9]+", "_", friendly).strip("_") or entity.split(".", 1)[1]
    prefix = word.capitalize()
    if clean.lower().startswith(prefix.lower()):
        clean = clean[len(prefix):].strip("_") or clean
    return f"{prefix}_{clean}"


def discover():
    with ha("/api/states") as r:
        states = json.load(r)
    found = {}
    for st in states:
        ent = st.get("entity_id", "")
        friendly = (st.get("attributes") or {}).get("friendly_name") or ent
        if ent.startswith("camera.") and any(w in (ent + " " + friendly).lower() for w in WORDS):
            found[stream_name(ent, friendly)] = ent
    return found


def ensure():
    existing = json.loads(urllib.request.urlopen(GO2RTC + "/api/streams", timeout=10).read())
    prefixes = tuple(w.capitalize() + "_" for w in WORDS) + tuple(n.split("_")[0] + "_" for n in NAMES.values())
    for old in [n for n in existing if n.startswith(prefixes) and n not in cams]:
        urllib.request.urlopen(urllib.request.Request(
            GO2RTC + "/api/streams?" + urllib.parse.urlencode({"src": old}), method="DELETE"), timeout=10)
    for sname, ent in cams.items():
        src = f"ffmpeg:http://127.0.0.1:{PORT}/ha/{ent}#video=h264"
        current = [p.get("url") for p in (existing.get(sname) or {}).get("producers") or []]
        if current != [src]:
            q = urllib.parse.urlencode({"name": sname, "src": src})
            urllib.request.urlopen(urllib.request.Request(GO2RTC + "/api/streams?" + q, method="PATCH"), timeout=10)
            log("aggiunta a go2rtc:", sname, "(", ent, ")")


def loop():
    global cams
    while True:
        try:
            cams = discover()
            log("telecamere da Home Assistant:", ", ".join(cams) or "nessuna")
            ensure()
        except Exception as e:
            log("errore:", e)
        time.sleep(300)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        m = re.fullmatch(r"/snap/([^/?]+)(\?.*)?", self.path)
        if m:
            ent = cams.get(urllib.parse.unquote(m.group(1)))
            if not ent:
                return self.send_error(404)
            try:
                with ha(f"/api/camera_proxy/{ent}", timeout=20) as r:
                    data = r.read()
            except Exception:
                return self.send_error(502)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Expose-Headers", "Last-Modified")
            self.send_header("Last-Modified", self.date_time_string(time.time()))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)
            return
        m = re.fullmatch(r"/ha/(camera\.[a-z0-9_]+)", self.path)
        if not m or self.client_address[0] != "127.0.0.1" or m.group(1) not in cams.values():
            return self.send_error(404)
        try:
            r = ha(f"/api/camera_proxy_stream/{m.group(1)}", timeout=30)
        except Exception:
            return self.send_error(502)
        self.send_response(200)
        self.send_header("Content-Type", r.headers.get("Content-Type", "multipart/x-mixed-replace"))
        self.end_headers()
        try:
            while True:
                chunk = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            r.close()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    if not (HA_URL and HA_TOKEN):
        log("Home Assistant non configurato (manca HA_URL o HA_TOKEN nel file .env): resto in attesa")
        while True:
            time.sleep(3600)
    threading.Thread(target=loop, daemon=True).start()
    log(f"ponte Home Assistant in ascolto sulla porta {PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
