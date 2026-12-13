"""Ponte Netatmo -> go2rtc.

Si collega all'account Netatmo con l'API ufficiale, trova le telecamere
(Welcome, Presence, videocitofono) e le aggiunge a go2rtc con il nome
"Netatmo_<nome>". Il link della diretta di Netatmo cambia spesso: il ponte lo
tiene aggiornato e lo serve a go2rtc da un indirizzo fisso.

Configurazione (file .env):
  NETATMO_CLIENT_ID, NETATMO_CLIENT_SECRET, NETATMO_REFRESH_TOKEN
Il refresh token viene rinnovato da Netatmo a ogni uso: quello nuovo e'
salvato in /data/netatmo_token.json.
"""
import json, os, re, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify

API = os.environ.get("NETATMO_API", "https://api.netatmo.com")
GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
PORT = int(os.environ.get("BRIDGE_PORT", "8091"))
TOKEN_FILE = os.environ.get("TOKEN_FILE", "/data/netatmo_token.json")
REFRESH_EVERY = 300                      # secondi tra un aggiornamento e l'altro
CAMERA_TYPES = {"NACamera", "NOC", "NDB", "NSD", "NCO"}

SNAPSHOT_TYPES = {"NDB"}                 # il videocitofono non da' la diretta via API: usiamo foto ravvicinate
SNAPSHOT_INTERVAL = 1.0                  # secondi tra una foto e l'altra
lock = threading.Lock()
last_forced_refresh = 0
cameras = {}                             # id -> {"name", "vpn_url"}
homes = set()                            # case Netatmo con telecamere (per leggere gli eventi)
EVENTS_EVERY = 10                        # secondi tra un controllo degli eventi e l'altro
RING_TYPES = {"incoming_call", "missed_call", "rtc"}   # arrivano come sotto-evento di "outdoor"
MOTION_TYPES = {"movement", "human", "animal", "vehicle", "person"}
MOTION_TEXT = {"human": "Persona rilevata", "person": "Persona rilevata", "animal": "Animale rilevato",
               "vehicle": "Veicolo rilevato", "movement": "Movimento rilevato"}
token = {}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def http(method, url, data=None, headers=None, timeout=15):
    body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------- Token ----------

def load_token():
    global token
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE) as f:
            token = json.load(f)
    else:
        rt = os.environ.get("NETATMO_REFRESH_TOKEN", "").strip()
        if not rt:
            sys.exit("Manca NETATMO_REFRESH_TOKEN nel file .env")
        token = {"refresh_token": rt, "access_token": "", "expires_at": 0}


def save_token():
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    tmp = TOKEN_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(token, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, TOKEN_FILE)


def access_token():
    if token.get("access_token") and time.time() < token.get("expires_at", 0) - 120:
        return token["access_token"]
    res = json.loads(http("POST", API + "/oauth2/token", {
        "grant_type": "refresh_token",
        "refresh_token": token["refresh_token"],
        "client_id": os.environ["NETATMO_CLIENT_ID"],
        "client_secret": os.environ["NETATMO_CLIENT_SECRET"],
    }))
    token.update(access_token=res["access_token"],
                 refresh_token=res.get("refresh_token", token["refresh_token"]),
                 expires_at=time.time() + int(res.get("expires_in", 10800)))
    save_token()
    log("token Netatmo rinnovato")
    return token["access_token"]


def api_get(path, **params):
    url = API + "/api/" + path + ("?" + urllib.parse.urlencode(params) if params else "")
    return json.loads(http("GET", url, headers={"Authorization": "Bearer " + access_token()}))["body"]


# ---------- Telecamere ----------

def stream_name(name):
    clean = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "telecamera"
    return "Netatmo_" + clean


def refresh_cameras():
    found = {}
    for home in api_get("homesdata").get("homes", []):
        names = {m["id"]: m.get("name", m["id"]) for m in home.get("modules", [])
                 if m.get("type") in CAMERA_TYPES}
        types = {m["id"]: m.get("type") for m in home.get("modules", [])}
        if not names:
            continue
        homes.add(home["id"])
        status = api_get("homestatus", home_id=home["id"])
        for m in status.get("home", {}).get("modules", []):
            if m.get("id") in names and m.get("vpn_url"):
                found[m["id"]] = {"name": names[m["id"]], "vpn_url": m["vpn_url"].rstrip("/"),
                                  "type": types.get(m["id"])}
        for cid, name in names.items():
            if cid not in found:
                log("telecamera senza diretta in questo momento:", name)
    with lock:
        cameras.clear()
        cameras.update(found)
    log("telecamere Netatmo:", ", ".join(c["name"] for c in found.values()) or "nessuna")


def ensure_streams():
    try:
        existing = json.loads(http("GET", GO2RTC + "/api/streams"))
    except Exception as e:
        log("go2rtc non risponde:", e)
        return
    with lock:
        items = list(cameras.items())
    for cid, cam in items:
        name = stream_name(cam["name"])
        qid = urllib.parse.quote(cid, safe='')
        if cam.get("type") in SNAPSHOT_TYPES:
            src = f"ffmpeg:http://127.0.0.1:{PORT}/mjpeg/{qid}#video=h264"
        else:
            src = f"ffmpeg:http://127.0.0.1:{PORT}/hls/{qid}.m3u8#video=copy#audio=opus"
        current = [p.get("url") for p in (existing.get(name) or {}).get("producers") or []]
        if current != [src]:
            q = urllib.parse.urlencode({"name": name, "src": src})
            http("PATCH", GO2RTC + "/api/streams?" + q)   # PATCH: in memoria, non tocca il file di configurazione
            log("aggiunta a go2rtc:", name)


# ---------- Server della playlist ----------

def playlist(cid, retry=True):
    with lock:
        cam = cameras.get(cid)
    if not cam:
        return None
    base = cam["vpn_url"] + "/live/files/high/"
    try:
        text = http("GET", base + "index.m3u8").decode()
    except Exception as e:
        if not retry:
            raise
        log("link della diretta non valido:", e)
        if not force_refresh():
            raise
        return playlist(cid, retry=False)
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "://" not in s:
            line = urllib.parse.urljoin(base, s)
        lines.append(line)
    return "\n".join(lines) + "\n"


def force_refresh():
    """Aggiorna i link al massimo una volta al minuto."""
    global last_forced_refresh
    if time.time() - last_forced_refresh < 60:
        return False
    last_forced_refresh = time.time()
    refresh_cameras()
    return True


def snapshot(cid):
    with lock:
        cam = cameras.get(cid)
    if not cam:
        return None
    try:
        return http("GET", cam["vpn_url"] + "/live/snapshot_720.jpg", timeout=10)
    except Exception as e:
        log("foto non disponibile:", e)
        force_refresh()
        return None


class Handler(BaseHTTPRequestHandler):
    def mjpeg(self, cid):
        first = snapshot(cid)
        if first is None:
            self.send_error(502)
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.end_headers()
        img, fails = first, 0
        try:
            while fails < 30:
                if img:
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(img)).encode() + b"\r\n\r\n" + img + b"\r\n")
                    self.wfile.flush()
                    fails = 0
                else:
                    fails += 1
                time.sleep(SNAPSHOT_INTERVAL)
                img = snapshot(cid)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        m = re.fullmatch(r"/snapshot/([^/]+)", self.path)      # una foto, per il riconoscimento auto
        if m:
            sname = urllib.parse.unquote(m.group(1))
            with lock:
                cid = next((c for c, cam in cameras.items() if stream_name(cam["name"]) == sname), None)
            img = snapshot(cid) if cid else None
            if not img:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(img)))
            self.end_headers()
            self.wfile.write(img)
            return
        m = re.fullmatch(r"/mjpeg/([^/]+)", self.path)
        if m:
            self.mjpeg(urllib.parse.unquote(m.group(1)))
            return
        m = re.fullmatch(r"/hls/([^/]+)\.m3u8", self.path)
        if not m:
            self.send_error(404)
            return
        try:
            body = playlist(urllib.parse.unquote(m.group(1)))
        except Exception as e:
            self.send_error(502, str(e)[:100])
            return
        if body is None:
            self.send_error(404)
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


# ---------- Notifiche (campanello e movimento) ----------

def event_image(ev, cid):
    """Foto dell'evento se Netatmo la da', altrimenti una foto dal vivo."""
    for key in ("snapshot", "vignette"):
        url = (ev.get(key) or {}).get("url")
        if url:
            try:
                return http("GET", url, timeout=10)
            except Exception:
                pass
    for sub in ev.get("subevents") or []:
        url = (sub.get("snapshot") or {}).get("url")
        if url:
            try:
                return http("GET", url, timeout=10)
            except Exception:
                pass
    return snapshot(cid)


def events_loop():
    seen = {}                             # id evento -> quando l'ho visto
    first = True
    while True:
        try:
            for hid in list(homes):
                body = api_get("getevents", home_id=hid, size=10)
                for ev in (body.get("home") or {}).get("events", []):
                    eid = ev.get("id")
                    if not eid or eid in seen:
                        continue
                    seen[eid] = time.time()
                    if first or time.time() - ev.get("time", 0) > 300:
                        continue          # eventi vecchi: non li notifico
                    cid = ev.get("module_id") or ev.get("device_id")
                    with lock:
                        name = (cameras.get(cid) or {}).get("name", "Netatmo")
                    etype = ev.get("type")
                    subtypes = {s.get("type") for s in ev.get("subevents") or []}
                    log("evento Netatmo:", etype, sorted(t for t in subtypes if t))
                    if etype in RING_TYPES or subtypes & RING_TYPES:
                        notify.send("🔔 Suona il campanello", name, event_image(ev, cid),
                                    key="ring:" + str(cid), cooldown=90, priority="urgent", log=print,
                                    stream=stream_name(name))
                    elif notify.MOTION and (etype in MOTION_TYPES or subtypes & MOTION_TYPES):
                        kind = etype if etype in MOTION_TYPES else next(iter(subtypes & MOTION_TYPES))
                        notify.send(f"{MOTION_TEXT.get(kind, 'Movimento rilevato')}", name, event_image(ev, cid),
                                    key="motion:" + str(cid), log=print)
            first = False
            seen = {k: t for k, t in seen.items() if time.time() - t < 3600}
        except Exception as e:
            log("eventi non letti:", e)
        time.sleep(EVENTS_EVERY)


def loop():
    last = 0
    while True:
        try:
            if time.time() - last > REFRESH_EVERY:
                refresh_cameras()
                last = time.time()
            ensure_streams()
        except Exception as e:
            log("errore:", e)
            last = time.time() - REFRESH_EVERY + 60     # riprova tra un minuto
        time.sleep(30)


if __name__ == "__main__":
    if not os.environ.get("NETATMO_CLIENT_ID", "").strip():
        log("Netatmo non configurato (manca NETATMO_CLIENT_ID nel file .env): resto in attesa")
        while True:
            time.sleep(3600)
    load_token()
    threading.Thread(target=loop, daemon=True).start()
    if notify.enabled():
        threading.Thread(target=events_loop, daemon=True).start()
        log("notifiche attive per il campanello" + (" e il movimento" if notify.MOTION else ""))
    log(f"ponte Netatmo in ascolto su 127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
