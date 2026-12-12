"""Registrazioni automatiche quando una telecamera vede auto o persone, in certi orari.

Le regole stanno in AUTO_RULES (docker-compose.yml), separate da virgola:
    telecamera : cosa : orario : secondi
    es.  netatmo:auto:0-6:30, giardino:persona:22-6:60
- telecamera: parte del nome (senza maiuscole), es. "netatmo" o "giardino"
- cosa: "auto" (auto, moto, bus) oppure "persona"
- orario: ora di inizio - ora di fine (22-6 vuol dire dalle 22:00 alle 06:00)
- secondi: durata della registrazione, salvata nell'Archivio
Parte solo se l'auto o la persona e' nuova o si muove: un'auto parcheggiata non fa partire nulla.
Nessuna notifica: le registrazioni finiscono solo nell'Archivio.

Riconoscimento: rete MobileNet-SSD (leggera, gira sul processore senza schede video).
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime

import cv2
import numpy as np

NETATMO = os.environ.get("NETATMO_BRIDGE", "http://127.0.0.1:8091")
GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
RTSP = os.environ.get("RTSP_URL", "rtsp://127.0.0.1:8554")
RECORDER = os.environ.get("RECORDER_URL", "http://127.0.0.1:8095")
MODEL_DIR = os.environ.get("MODEL_DIR", "/model")
RULES_TEXT = os.environ.get("AUTO_RULES", "netatmo:auto:0-6:30")
CONFIDENCE = float(os.environ.get("AUTO_CONFIDENCE", "0.5"))
INTERVAL = 1.0
MOVE = 0.04            # spostamento minimo (frazione dell'immagine) per dire che si muove
# Classi della rete MobileNet-SSD (VOC)
KINDS = {"auto": {6: "bus", 7: "auto", 14: "moto"}, "persona": {15: "persona"}}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def parse_rules(text):
    rules = []
    for part in text.split(","):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) != 4 or bits[1] not in KINDS:
            if part.strip():
                log("regola non valida, la salto:", part.strip())
            continue
        start, end = (int(x) for x in bits[2].split("-"))
        rules.append({"cam": bits[0].lower(), "kind": bits[1], "start": start, "end": end, "seconds": int(bits[3])})
    return rules


def in_window(rule, now=None):
    h = (now or datetime.now()).hour
    s, e = rule["start"], rule["end"]
    return s <= h < e if s < e else (h >= s or h < e)


def load_net():
    return cv2.dnn.readNetFromCaffe(os.path.join(MODEL_DIR, "deploy.prototxt"),
                                    os.path.join(MODEL_DIR, "mobilenet_iter_73000.caffemodel"))


def detect(net, img, kind):
    """Oggetti del tipo cercato: [(nome, fiducia, (cx, cy, w, h) in frazioni)]."""
    classes = KINDS[kind]
    blob = cv2.dnn.blobFromImage(cv2.resize(img, (300, 300)), 0.007843, (300, 300), 127.5)
    net.setInput(blob)
    out = net.forward()
    found = []
    for det in out[0, 0]:
        cls, conf = int(det[1]), float(det[2])
        if cls in classes and conf >= CONFIDENCE:
            x1, y1, x2, y2 = [float(v) for v in det[3:7]]
            found.append((classes[cls], conf, ((x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1)))
    return found


def is_new_or_moving(found, previous):
    """Vero se c'e' qualcosa di nuovo o che si e' spostato rispetto a quello visto poco prima."""
    for _, _, (cx, cy, w, h) in found:
        if not any(abs(cx - px) < MOVE and abs(cy - py) < MOVE and abs(w - pw) < 2 * MOVE
                   for _, _, (px, py, pw, ph) in previous):
            return True
    return False


class RtspReader:
    """Legge di continuo un flusso video (es. Tapo) e tiene l'ultima immagine."""

    def __init__(self, stream):
        self.stream, self.frame, self.stop = stream, None, False
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        url = f"{RTSP}/{urllib.parse.quote(self.stream, safe='')}"
        while not self.stop:
            cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
            while not self.stop and cap.isOpened():
                ok, img = cap.read()
                if not ok:
                    break
                self.frame = img
            cap.release()
            if not self.stop:
                time.sleep(5)

    def close(self):
        self.stop = True


def netatmo_frame(stream):
    url = NETATMO + "/snapshot/" + urllib.parse.quote(stream, safe="")
    with urllib.request.urlopen(url, timeout=10) as r:
        data = r.read()
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def all_streams():
    with urllib.request.urlopen(GO2RTC + "/api/streams", timeout=5) as r:
        return list(json.load(r))


def record(stream, seconds, label):
    q = urllib.parse.urlencode({"name": stream, "seconds": seconds, "label": label})
    req = urllib.request.Request(RECORDER + "/rec/start?" + q, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r).get("ok")


def main():
    rules = parse_rules(RULES_TEXT)
    net = load_net()
    for r in rules:
        log(f"{r['cam']}: registra {r['seconds']} secondi se vede {r['kind']} "
            f"dalle {r['start']:02d}:00 alle {r['end']:02d}:00")
    history, busy_until, readers = {}, {}, {}
    names, names_at = [], 0
    while True:
        t0 = time.time()
        if time.time() - names_at > 300:
            try:
                names, names_at = all_streams(), time.time()
            except Exception as e:
                log("go2rtc non risponde:", e)
        active = set()
        for r in rules:
            if not in_window(r):
                continue
            for s in [n for n in names if r["cam"] in n.lower() and not n.endswith("_hd")]:
                key = (s, r["kind"])
                active.add(key)
                try:
                    if s.startswith("Netatmo_"):
                        img = netatmo_frame(s)
                    else:
                        if s not in readers:
                            readers[s] = RtspReader(s)
                            log("guardo", s)
                        img = readers[s].frame
                    if img is None:
                        continue
                    found = detect(net, img, r["kind"])
                    first = key not in history       # primo controllo: chi e' gia' li' e' fermo
                    recent = [f for t, lst in history.get(key, []) if time.time() - t < 5 for f in lst]
                    history[key] = [(t, l) for t, l in history.get(key, []) if time.time() - t < 5] + [(time.time(), found)]
                    if found and not first and time.time() > busy_until.get(s, 0) and is_new_or_moving(found, recent):
                        target = s + "_hd" if s + "_hd" in names else s     # registra in qualita' piena se c'e'
                        label = found[0][0]
                        if record(target, r["seconds"], label):
                            busy_until[s] = time.time() + r["seconds"] + 5
                            log(f"{label} su {s} ({found[0][1]:.0%}): registro {r['seconds']} secondi")
                except Exception as e:
                    log("errore su", s, ":", e)
        # fuori orario: smetto di leggere i video e dimentico la storia
        for key in [k for k in history if k not in active]:
            del history[key]
        for s in [s for s in readers if not any(k[0] == s for k in active)]:
            readers.pop(s).close()
            log("smetto di guardare", s)
        time.sleep(max(0.1, INTERVAL - (time.time() - t0)) if active else 30)


if __name__ == "__main__":
    main()
