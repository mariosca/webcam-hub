"""Ponte Eufy -> go2rtc.

Si collega a eufy-security-ws (che a sua volta usa il secondo account Eufy),
trova le telecamere e le aggiunge a go2rtc come "Eufy_<nome>". La diretta parte
solo quando qualcuno guarda quella telecamera e si ferma quando smette, per non
consumare la batteria.
"""
import json, os, re, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eufy_ws import EufyWS

WS = os.environ.get("EUFY_WS_URL", "ws://127.0.0.1:3000")
GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
PORT = int(os.environ.get("EUFY_BRIDGE_PORT", "8092"))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def stream_name(name):
    return "Eufy_" + (re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "telecamera")


def discover():
    ws = EufyWS(WS)
    try:
        state = ws.start().get("state", {})
        if not state.get("driver", {}).get("connected", True):
            log("eufy-security-ws non e' ancora collegato all'account Eufy (controlla i suoi messaggi: docker logs webcam-hub-eufy-ws)")
        cams = {}
        for serial in state.get("devices", []):
            if isinstance(serial, dict):
                serial = serial.get("serialNumber")
            props = ws.command("device.get_properties", serialNumber=serial).get("properties", {})
            cams[serial] = props.get("name") or serial
        return cams
    finally:
        ws.close()


def ensure(cams):
    existing = json.loads(urllib.request.urlopen(GO2RTC + "/api/streams", timeout=10).read())
    for serial, name in cams.items():
        sname = stream_name(name)
        src = f"ffmpeg:http://127.0.0.1:{PORT}/eufy/{urllib.parse.quote(serial)}#video=copy"
        current = [p.get("url") for p in (existing.get(sname) or {}).get("producers") or []]
        if current != [src]:
            q = urllib.parse.urlencode({"name": sname, "src": src})
            urllib.request.urlopen(urllib.request.Request(GO2RTC + "/api/streams?" + q, method="PATCH"), timeout=10)
            log("aggiunta a go2rtc:", sname)


class Live(BaseHTTPRequestHandler):
    """GET /eufy/<seriale>: diretta H.264 grezza, finche' go2rtc resta collegato."""

    def do_GET(self):
        m = re.fullmatch(r"/eufy/([^/]+)", self.path)
        if not m:
            self.send_error(404)
            return
        serial = urllib.parse.unquote(m.group(1))
        ws = None
        try:
            ws = EufyWS(WS)
            ws.start()
            ws.command("device.start_livestream", serialNumber=serial)
        except Exception as e:
            log("diretta non avviata per", serial, ":", e)
            if ws:
                ws.close()
            self.send_error(502)
            return
        log("diretta avviata:", serial)
        self.send_response(200)
        self.send_header("Content-Type", "video/h264")
        self.end_headers()
        try:
            while True:
                msg = ws.recv()
                ev = msg.get("event") if msg.get("type") == "event" else None
                if not ev or ev.get("serialNumber") != serial:
                    continue
                if ev.get("event") == "livestream video data":
                    self.wfile.write(bytes((ev.get("buffer") or {}).get("data", [])))
                    self.wfile.flush()
                elif ev.get("event") == "livestream stopped":
                    break
        except (BrokenPipeError, ConnectionResetError, ConnectionError, OSError):
            pass
        try:
            ws.send({"messageId": "stop", "command": "device.stop_livestream", "serialNumber": serial})
        except Exception:
            pass
        ws.close()
        log("diretta fermata:", serial)

    def log_message(self, *a):
        pass


def loop():
    cams, last = {}, 0
    while True:
        try:
            if not cams or time.time() - last > 1800:
                cams = discover()
                last = time.time()
                log("telecamere Eufy:", ", ".join(cams.values()) or "nessuna")
            ensure(cams)
        except Exception as e:
            log("errore:", e)
            cams = {}
        time.sleep(60)


if __name__ == "__main__":
    if not os.environ.get("EUFY_USERNAME", "").strip():
        log("Eufy non configurato (manca EUFY_USERNAME nel file .env): resto in attesa")
        while True:
            time.sleep(3600)
    threading.Thread(target=loop, daemon=True).start()
    log(f"ponte Eufy in ascolto su 127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Live).serve_forever()
