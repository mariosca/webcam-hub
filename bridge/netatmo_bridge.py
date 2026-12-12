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

API = os.environ.get("NETATMO_API", "https://api.netatmo.com")
GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
PORT = int(os.environ.get("BRIDGE_PORT", "8091"))
TOKEN_FILE = os.environ.get("TOKEN_FILE", "/data/netatmo_token.json")
REFRESH_EVERY = 300                      # secondi tra un aggiornamento e l'altro
CAMERA_TYPES = {"NACamera", "NOC", "NDB", "NSD", "NCO"}

lock = threading.Lock()
cameras = {}                             # id -> {"name", "vpn_url"}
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
        if not names:
            continue
        status = api_get("homestatus", home_id=home["id"])
        for m in status.get("home", {}).get("modules", []):
            if m.get("id") in names and m.get("vpn_url"):
                found[m["id"]] = {"name": names[m["id"]], "vpn_url": m["vpn_url"].rstrip("/")}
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
        src = f"ffmpeg:http://127.0.0.1:{PORT}/hls/{urllib.parse.quote(cid, safe='')}.m3u8#video=copy#audio=opus"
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
        log("link della diretta scaduto, lo aggiorno:", e)
        refresh_cameras()
        return playlist(cid, retry=False)
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "://" not in s:
            line = urllib.parse.urljoin(base, s)
        lines.append(line)
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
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
    log(f"ponte Netatmo in ascolto su 127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
