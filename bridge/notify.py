"""Notifiche sull'iPhone tramite ntfy (app gratuita, nessun account).

Configurazione (file .env):
  NTFY_TOPIC   nome segreto del canale (creato dal comando di installazione)
  NTFY_URL     server ntfy, di solito https://ntfy.sh
  APP_URL      indirizzo della web app, aperto toccando la notifica
Ogni telecamera manda al massimo una notifica ogni COOLDOWN secondi (il campanello sempre).
"""
import os
import threading
import time
import urllib.parse
import urllib.request

NTFY_URL = os.environ.get("NTFY_URL", "https://ntfy.sh").rstrip("/")
TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
APP_URL = os.environ.get("APP_URL", "http://webcam-hub:1984/")
# Notifiche anche per il movimento (Mario le vuole solo per il campanello: spente)
MOTION = os.environ.get("NOTIFY_MOTION", "0") == "1"
COOLDOWN = int(os.environ.get("NTFY_COOLDOWN", "120"))
_last = {}
_lock = threading.Lock()


def enabled():
    return bool(TOPIC)


def send(title, message, image=None, key=None, cooldown=None, priority="high", tags="", log=print):
    """Manda una notifica (con foto se c'e'). Restituisce True se e' partita."""
    if not TOPIC:
        return False
    cooldown = COOLDOWN if cooldown is None else cooldown
    if key:
        with _lock:
            if time.time() - _last.get(key, 0) < cooldown:
                return False
            _last[key] = time.time()
    params = {"title": title, "message": message, "priority": priority, "click": APP_URL}
    if tags:
        params["tags"] = tags
    if image:
        params["filename"] = "foto.jpg"
    url = f"{NTFY_URL}/{urllib.parse.quote(TOPIC)}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=image or b"", method="PUT" if image else "POST")
    try:
        urllib.request.urlopen(req, timeout=20).read()
        log(time.strftime("%H:%M:%S"), "notifica inviata:", title)
        return True
    except Exception as e:
        log(time.strftime("%H:%M:%S"), "notifica non inviata:", e)
        return False


def send_async(*a, **kw):
    threading.Thread(target=send, args=a, kwargs=kw, daemon=True).start()
