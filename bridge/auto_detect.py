"""Riconoscimento auto di notte sul campanello Netatmo.

Dalle 00:00 alle 06:00 guarda una foto al secondo del campanello Netatmo. Se vede
un'auto (o moto, bus, camion) che si muove, registra 30 secondi e li salva
nell'Archivio, segnati come "Auto". Un'auto parcheggiata e ferma non fa partire nulla.

Riconoscimento: rete MobileNet-SSD (leggera, gira sul processore senza schede video).
Configurazione (docker-compose.yml): AUTO_START, AUTO_END (ore), AUTO_SECONDS, AUTO_CAMERAS.
"""
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime

import cv2
import numpy as np

NETATMO = os.environ.get("NETATMO_BRIDGE", "http://127.0.0.1:8091")
GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
RECORDER = os.environ.get("RECORDER_URL", "http://127.0.0.1:8095")
MODEL_DIR = os.environ.get("MODEL_DIR", "/model")
START = int(os.environ.get("AUTO_START", "0"))        # ora di inizio (compresa)
END = int(os.environ.get("AUTO_END", "6"))            # ora di fine (esclusa)
SECONDS = int(os.environ.get("AUTO_SECONDS", "30"))
CAMERAS = [c.strip() for c in os.environ.get("AUTO_CAMERAS", "").split(",") if c.strip()]  # vuoto = tutte le Netatmo
CONFIDENCE = float(os.environ.get("AUTO_CONFIDENCE", "0.5"))
INTERVAL = 1.0
MOVE = 0.04            # spostamento minimo (frazione della larghezza) per dire che l'auto si muove
# Classi della rete MobileNet-SSD (VOC): 6 bus, 7 auto, 14 moto
VEHICLES = {6: "bus", 7: "auto", 14: "moto"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def in_window(now=None):
    h = (now or datetime.now()).hour
    return START <= h < END if START < END else (h >= START or h < END)


def load_net():
    return cv2.dnn.readNetFromCaffe(os.path.join(MODEL_DIR, "deploy.prototxt"),
                                    os.path.join(MODEL_DIR, "mobilenet_iter_73000.caffemodel"))


def vehicles(net, img):
    """Restituisce i veicoli trovati: [(tipo, fiducia, (cx, cy, w, h) in frazioni)]."""
    blob = cv2.dnn.blobFromImage(cv2.resize(img, (300, 300)), 0.007843, (300, 300), 127.5)
    net.setInput(blob)
    out = net.forward()
    found = []
    for det in out[0, 0]:
        cls, conf = int(det[1]), float(det[2])
        if cls in VEHICLES and conf >= CONFIDENCE:
            x1, y1, x2, y2 = [float(v) for v in det[3:7]]
            found.append((VEHICLES[cls], conf, ((x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1)))
    return found


def is_new_or_moving(found, previous):
    """Vero se c'e' un veicolo nuovo o che si e' spostato rispetto ai veicoli visti poco prima."""
    for _, _, (cx, cy, w, h) in found:
        if not any(abs(cx - px) < MOVE and abs(cy - py) < MOVE and abs(w - pw) < 2 * MOVE
                   for _, _, (px, py, pw, ph) in previous):
            return True
    return False


def streams():
    with urllib.request.urlopen(GO2RTC + "/api/streams", timeout=5) as r:
        names = [n for n in json.load(r) if n.startswith("Netatmo_") and not n.endswith("_hd")]
    return [n for n in names if not CAMERAS or n in CAMERAS or n.removeprefix("Netatmo_") in CAMERAS]


def frame(stream):
    url = NETATMO + "/snapshot/" + urllib.parse.quote(stream, safe="")
    with urllib.request.urlopen(url, timeout=10) as r:
        data = r.read()
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def record(stream, kind):
    q = urllib.parse.urlencode({"name": stream, "seconds": SECONDS, "label": kind})
    req = urllib.request.Request(RECORDER + "/rec/start?" + q, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r).get("ok")


def main():
    net = load_net()
    log(f"riconoscimento auto attivo dalle {START:02d}:00 alle {END:02d}:00, registra {SECONDS} secondi")
    history = {}            # stream -> [(quando, veicoli trovati)]
    busy_until = {}         # stream -> fine della registrazione in corso
    cams, cams_at = [], 0
    while True:
        if not in_window():
            history.clear()
            time.sleep(30)
            continue
        if time.time() - cams_at > 300:
            try:
                cams, cams_at = streams(), time.time()
            except Exception as e:
                log("go2rtc non risponde:", e)
        t0 = time.time()
        for s in cams:
            try:
                img = frame(s)
                if img is None:
                    continue
                found = vehicles(net, img)
                first = s not in history          # primo controllo: un'auto gia' li' e' parcheggiata
                recent = [f for t, lst in history.get(s, []) if time.time() - t < 5 for f in lst]
                history[s] = [(t, l) for t, l in history.get(s, []) if time.time() - t < 5] + [(time.time(), found)]
                if found and not first and time.time() > busy_until.get(s, 0) and is_new_or_moving(found, recent):
                    kind = found[0][0]
                    if record(s, kind):
                        busy_until[s] = time.time() + SECONDS + 5
                        log(f"{kind} in movimento su {s} ({found[0][1]:.0%}): registro {SECONDS} secondi")
            except Exception as e:
                log("errore su", s, ":", e)
        time.sleep(max(0.1, INTERVAL - (time.time() - t0)))


if __name__ == "__main__":
    main()
