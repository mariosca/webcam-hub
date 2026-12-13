"""Ultima immagine di ogni telecamera, salvata sul server.

- Mentre qualcuno guarda una telecamera, ne salva un'immagine ogni 15 secondi.
- Le telecamere alimentate a corrente vengono fotografate anche ogni 10 minuti,
  pure se nessuno guarda. Quelle a batteria (Eufy, Blink) no, per non svegliarle.
Le immagini sono servite su http://<server>:8094/poster/<nome>, per tutti i dispositivi.
"""
import json, os, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify

GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
DIR = os.environ.get("POSTER_DIR", "/data/posters")
PORT = int(os.environ.get("POSTER_PORT", "8094"))
BATTERY = ("Eufy_", "Blink_", "Canary_")   # non svegliate: foto dal loro ponte
IDLE_EVERY = 600
os.makedirs(DIR, exist_ok=True)
last_idle = {}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def path(name):
    return os.path.join(DIR, urllib.parse.quote(name, safe="") + ".jpg")


NETATMO = os.environ.get("NETATMO_BRIDGE", "http://127.0.0.1:8091")


def grab(name):
    if name.startswith("Netatmo_"):        # foto presa direttamente da Netatmo (piu' veloce e sicura)
        url = NETATMO + "/snapshot/" + urllib.parse.quote(name, safe="")
    else:
        url = GO2RTC + "/api/frame.jpeg?" + urllib.parse.urlencode({"src": name})
    try:
        data = urllib.request.urlopen(url, timeout=20).read()
    except Exception as e:
        log("immagine non presa per", name, ":", e)
        return
    if len(data) > 1000:
        tmp = path(name) + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path(name))


def loop():
    while True:
        try:
            streams = json.loads(urllib.request.urlopen(GO2RTC + "/api/streams", timeout=10).read())
            for name, info in streams.items():
                if name.endswith("_hd"):
                    continue
                watched = any(info2.get("consumers") for info2 in (info, streams.get(name + "_hd") or {}))
                if watched:
                    grab(name)
                elif not name.startswith(BATTERY) and time.time() - last_idle.get(name, 0) > IDLE_EVERY:
                    last_idle[name] = time.time()
                    grab(name)
        except Exception as e:
            log("errore:", e)
        time.sleep(15)


class Handler(BaseHTTPRequestHandler):
    def send_json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        # Notifica di prova, con l'ultima immagine salvata di una telecamera a corrente
        if self.path.split("?")[0] != "/notify/test":
            self.send_error(404)
            return
        # prova con la foto del campanello Netatmo, se c'e'
        try:
            streams = json.loads(urllib.request.urlopen(GO2RTC + "/api/streams", timeout=10).read())
            for n in streams:
                if n.startswith("Netatmo_") and not n.endswith("_hd"):
                    grab(n)
        except Exception:
            pass
        files = sorted((f for f in os.listdir(DIR) if f.endswith(".jpg")),
                       key=lambda f: (not f.startswith("Netatmo_"), f.startswith(BATTERY), f.startswith("Prova"),
                                      -os.path.getmtime(os.path.join(DIR, f))))
        image, cam = None, ""
        if files:
            with open(os.path.join(DIR, files[0]), "rb") as f:
                image = f.read()
            cam = urllib.parse.unquote(files[0][:-4]).replace("_", " ")
        ok = notify.send("Prova notifica", f"Foto di: {cam}" if cam else "Nessuna foto disponibile", image, log=print,
                         stream=urllib.parse.unquote(files[0][:-4]) if files else None)
        self.send_json({"ok": ok, "enabled": notify.enabled()})

    def do_GET(self):
        if self.path.split("?")[0] == "/notify/info":
            return self.send_json({"enabled": notify.enabled(), "topic": notify.TOPIC, "server": notify.NTFY_URL})
        name = urllib.parse.unquote(self.path.split("?")[0].removeprefix("/poster/"))
        p = path(name)
        if not self.path.startswith("/poster/") or not os.path.exists(p):
            self.send_error(404)
            return
        with open(p, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Last-Modified", self.date_time_string(os.path.getmtime(p)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "Last-Modified")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=loop, daemon=True).start()
    log(f"immagini delle telecamere sulla porta {PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
