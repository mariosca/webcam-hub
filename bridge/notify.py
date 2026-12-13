"""Notifiche sull'iPhone tramite ntfy (app gratuita) e/o l'app di Home Assistant.

Configurazione (file .env):
  NTFY_TOPIC   nome segreto del canale (creato dal comando di installazione)
  NTFY_URL     server ntfy, di solito https://ntfy.sh
  APP_URL      indirizzo della web app, aperto toccando la notifica
  HA_URL, HA_TOKEN, HA_NOTIFY   Home Assistant (es. http://192.168.1.x:8123, codice di accesso,
                                servizio mobile_app_iphone_di_mario): creati da ha_setup.sh
Ogni telecamera manda al massimo una notifica ogni COOLDOWN secondi (il campanello sempre).
"""
import json
import os
import urllib.parse as _up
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
HA_URL = os.environ.get("HA_URL", "").rstrip("/")
HA_TOKEN = os.environ.get("HA_TOKEN", "").strip()
HA_NOTIFY = os.environ.get("HA_NOTIFY", "").strip().removeprefix("notify.")
# Per l'app di Home Assistant la foto deve avere un indirizzo: la salvo tra le immagini del server
IMAGE_DIR = os.environ.get("NOTIFY_IMAGE_DIR", "/data/posters")
IMAGE_BASE = os.environ.get("NOTIFY_IMAGE_BASE", "http://%s:8094/poster/" % (_up.urlparse(APP_URL).hostname or "webcam-hub"))
_last = {}
_lock = threading.Lock()


def enabled():
    return bool(TOPIC) or ha_enabled()


def ha_enabled():
    return bool(HA_URL and HA_TOKEN and HA_NOTIFY)


def _save_image(image):
    """Salva la foto per Home Assistant e restituisce il suo indirizzo (tiene le ultime 30)."""
    if not image or not os.path.isdir(IMAGE_DIR):
        return None
    name = "notifica-%d" % int(time.time() * 1000)
    with open(os.path.join(IMAGE_DIR, name + ".jpg"), "wb") as f:
        f.write(image)
    old = sorted(f for f in os.listdir(IMAGE_DIR) if f.startswith("notifica-"))
    for f in old[:-30]:
        try:
            os.remove(os.path.join(IMAGE_DIR, f))
        except OSError:
            pass
    return IMAGE_BASE + name


def _upload_ha(image, log=print):
    """Carica la foto nei Media di Home Assistant: l'app dell'iPhone la scarica da li', anche fuori casa."""
    name = "campanello-%d.jpg" % int(time.time())
    boundary = "----webcamhub%d" % int(time.time() * 1000)
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="media_content_id"\r\n\r\nmedia-source://media_source/local/.\r\n'.encode(),
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode(),
        image, f"\r\n--{boundary}--\r\n".encode()]
    req = urllib.request.Request(f"{HA_URL}/api/media_source/local_source/upload", data=b"".join(parts), method="POST",
                                 headers={"Authorization": "Bearer " + HA_TOKEN,
                                          "Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        res = json.loads(urllib.request.urlopen(req, timeout=20).read() or b"{}")
        mid = res.get("media_content_id", "")            # media-source://media_source/local/<nome>
        path = mid.split("media_source/local/", 1)[-1] if "media_source/local/" in mid else name
        return "/media/local/" + path
    except Exception as e:
        log(time.strftime("%H:%M:%S"), "foto non caricata su Home Assistant:", e)
        return None


def send_ha(title, message, image=None, priority="high", log=print, click=None):
    data = {"url": click or APP_URL, "clickAction": click or APP_URL,
            "push": {"sound": "default", "interruption-level": "time-sensitive" if priority in ("high", "urgent") else "active"}}
    local = _save_image(image)                     # foto sul server delle telecamere (pagina a tutto schermo)
    url = (_upload_ha(image, log) if image else None) or local
    if url:
        data["image"] = url                        # miniatura nella notifica
    if local:
        # toccando la notifica si apre solo la foto, a tutto schermo
        data["url"] = data["clickAction"] = local
    body = json.dumps({"title": title, "message": message, "data": data}).encode()
    req = urllib.request.Request(f"{HA_URL}/api/services/notify/{HA_NOTIFY}", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + HA_TOKEN, "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=20).read()
        log(time.strftime("%H:%M:%S"), "notifica Home Assistant inviata:", title)
        return True
    except Exception as e:
        log(time.strftime("%H:%M:%S"), "notifica Home Assistant non inviata:", e)
        return False


def send(title, message, image=None, key=None, cooldown=None, priority="high", tags="", log=print, stream=None):
    """Manda una notifica (con foto se c'e'). Restituisce True se e' partita."""
    if not enabled():
        return False
    cooldown = COOLDOWN if cooldown is None else cooldown
    if key:
        with _lock:
            if time.time() - _last.get(key, 0) < cooldown:
                return False
            _last[key] = time.time()
    # toccando la notifica si apre l'app direttamente sulla diretta di quella telecamera
    click = APP_URL + ("#zoom=" + _up.quote(stream) if stream else "")
    ok_ha = send_ha(title, message, image, priority, log, click) if ha_enabled() else False
    if not TOPIC:
        return ok_ha
    params = {"title": title, "message": message, "priority": priority, "click": click}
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
        return ok_ha


def send_async(*a, **kw):
    threading.Thread(target=send, args=a, kwargs=kw, daemon=True).start()
