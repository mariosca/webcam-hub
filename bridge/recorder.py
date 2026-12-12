"""Registrazioni audio-video delle telecamere, salvate sul server.

- POST   /rec/start?name=<stream>   inizia a registrare (al massimo MAX_MINUTES minuti)
- POST   /rec/stop?name=<stream>    ferma e chiude il file
- GET    /rec/status                telecamere che stanno registrando
- GET    /rec/list                  archivio diviso per giorno
- GET    /rec/file/<giorno>/<id>.mp4  il filmato (con supporto Range, serve a Safari)
- DELETE /rec/file/<giorno>/<id>    cancella un filmato

I file stanno in REC_DIR/<AAAA-MM-GG>/<HHMMSS>_<telecamera>.mp4 con accanto un .json.
Quando lo spazio supera MAX_GB, o un filmato e' piu' vecchio di KEEP_DAYS giorni,
i filmati piu' vecchi vengono cancellati da soli.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
RTSP = os.environ.get("RTSP_URL", "rtsp://127.0.0.1:8554")
DIR = os.environ.get("REC_DIR", "/data/recordings")
PORT = int(os.environ.get("REC_PORT", "8095"))
MAX_GB = float(os.environ.get("REC_MAX_GB", "5"))
KEEP_DAYS = int(os.environ.get("REC_KEEP_DAYS", "30"))
MAX_MINUTES = int(os.environ.get("REC_MAX_MINUTES", "60"))
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")

ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}/\d{6}_[A-Za-z0-9_-]+$")
active = {}          # stream -> {"proc", "path", "start"}
lock = threading.Lock()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def slug(name):
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")[:60] or "cam"


def streams():
    with urllib.request.urlopen(GO2RTC + "/api/streams", timeout=5) as r:
        return json.load(r) or {}


def write_meta(path, meta):
    tmp = path[:-4] + ".json.tmp"
    with open(tmp, "w") as f:
        json.dump(meta, f)
    os.replace(tmp, path[:-4] + ".json")


def start(name, seconds=None, label=None):
    with lock:
        if name in active:
            return active[name]["start"]
    if name not in streams():
        raise ValueError("telecamera sconosciuta")
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    os.makedirs(os.path.join(DIR, day), exist_ok=True)
    path = os.path.join(DIR, day, f"{now:%H%M%S}_{slug(name)}.mp4")
    src = f"{RTSP}/{urllib.parse.quote(name, safe='')}"
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
           "-rtsp_transport", "tcp", "-timeout", "15000000", "-i", src,
           "-map", "0:v:0", "-map", "0:a:0?",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "64k",
           "-t", str(min(int(seconds or MAX_MINUTES * 60), MAX_MINUTES * 60)), "-movflags", "+faststart", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    meta = {"cam": name, "start": now.isoformat(timespec="seconds"), "seconds": None, "label": label}
    write_meta(path, meta)
    with lock:
        active[name] = {"proc": proc, "path": path, "start": meta["start"], "t0": time.time()}
    threading.Thread(target=watch, args=(name, proc, path, meta), daemon=True).start()
    log("registro", name, "->", path)
    return meta["start"]


def watch(name, proc, path, meta):
    """Aspetta la fine di ffmpeg (stop, limite di durata o errore) e chiude il filmato."""
    err = proc.stderr.read().decode(errors="replace").strip()
    proc.wait()
    with lock:
        info = active.pop(name, None)
    t0 = info["t0"] if info else time.time()
    if not os.path.exists(path) or os.path.getsize(path) < 1024:
        log("registrazione fallita", name, err[-300:])
        for p in (path, path[:-4] + ".json"):
            if os.path.exists(p):
                os.remove(p)
        return
    meta["seconds"] = duration(path) or round(time.time() - t0)
    write_meta(path, meta)
    log("salvato", path, meta["seconds"], "s")


def duration(path):
    """Durata vera del filmato, letta dal file."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", path], capture_output=True, text=True, timeout=20)
        return round(float(out.stdout.strip()))
    except Exception:
        return None


def stop(name, wait=True):
    with lock:
        info = active.get(name)
    if not info:
        return False
    proc = info["proc"]
    try:
        proc.stdin.write(b"q")          # ffmpeg chiude bene il file mp4
        proc.stdin.flush()
    except Exception:
        proc.send_signal(signal.SIGINT)
    if wait:
        for _ in range(100):
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            for _ in range(50):
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
        if proc.poll() is None:
            proc.kill()
    return True


def recordings():
    days = {}
    if not os.path.isdir(DIR):
        return days
    for day in sorted(os.listdir(DIR), reverse=True):
        d = os.path.join(DIR, day)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d), reverse=True):
            if not f.endswith(".mp4"):
                continue
            p = os.path.join(d, f)
            try:
                with open(p[:-4] + ".json") as fh:
                    meta = json.load(fh)
            except Exception:
                meta = {"cam": f[7:-4], "start": None, "seconds": None}
            days.setdefault(day, []).append({
                "id": f"{day}/{f[:-4]}", "cam": meta.get("cam"), "start": meta.get("start"),
                "seconds": meta.get("seconds"), "size": os.path.getsize(p), "label": meta.get("label"),
                "seen": bool(meta.get("seen")),
                "recording": meta.get("seconds") is None and any(a["path"] == p for a in active.values()),
            })
    return days


def mark_seen(rid):
    if not ID_RE.match(rid):
        return False
    p = os.path.join(DIR, rid + ".json")
    try:
        with open(p) as f:
            meta = json.load(f)
    except Exception:
        return False
    meta["seen"] = True
    write_meta(p[:-5] + ".mp4", meta)
    return True


def used_bytes():
    total = 0
    for root, _, files in os.walk(DIR):
        for f in files:
            total += os.path.getsize(os.path.join(root, f))
    return total


def delete(rid):
    base = os.path.join(DIR, rid)
    with lock:
        if any(a["path"] == base + ".mp4" for a in active.values()):
            return False
    for ext in (".mp4", ".json"):
        if os.path.exists(base + ext):
            os.remove(base + ext)
    d = os.path.dirname(base)
    if os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
    return True


def cleanup():
    """Cancella i filmati troppo vecchi e, se serve spazio, i piu' vecchi in assoluto."""
    while True:
        try:
            limit = time.time() - KEEP_DAYS * 86400
            items = []
            for day, lst in recordings().items():
                for it in lst:
                    if not it["recording"]:
                        p = os.path.join(DIR, it["id"] + ".mp4")
                        items.append((os.path.getmtime(p), it["id"], it["size"]))
            items.sort()
            used = used_bytes()
            for mtime, rid, size in items:
                if mtime < limit or used > MAX_GB * 1e9:
                    delete(rid)
                    used -= size
                    log("pulizia: cancellato", rid)
            # se il disco del server e' quasi pieno, ferma le registrazioni
            if shutil.disk_usage(DIR).free < 500e6:
                for name in list(active):
                    log("disco quasi pieno, fermo", name)
                    stop(name, wait=False)
        except Exception as e:
            log("errore pulizia:", e)
        time.sleep(60)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Expose-Headers", "Content-Range, Content-Length")

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def query_name(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        return (q.get("name") or [""])[0]

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        name = self.query_name()
        try:
            if path == "/rec/start" and name:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                secs = (q.get("seconds") or [None])[0]
                label = (q.get("label") or [None])[0]
                return self.send_json({"ok": True, "start": start(name, int(secs) if secs else None, label)})
            if path == "/rec/seen":                       # filmato guardato: toglie il numerino
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                return self.send_json({"ok": mark_seen(rid)})
            if path == "/rec/stop" and name:
                return self.send_json({"ok": stop(name)})
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 404)
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)}, 500)
        self.send_json({"ok": False}, 404)

    def do_DELETE(self):
        path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        rid = path[len("/rec/file/"):] if path.startswith("/rec/file/") else ""
        if rid.endswith(".mp4"):
            rid = rid[:-4]
        if not ID_RE.match(rid):
            return self.send_json({"ok": False}, 404)
        ok = delete(rid)
        self.send_json({"ok": ok}, 200 if ok else 409)

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        if path == "/rec/status":
            with lock:
                return self.send_json({n: a["start"] for n, a in active.items()})
        if path == "/rec/list":
            days = recordings()
            return self.send_json({"days": [{"date": d, "items": days[d]} for d in days],
                                   "used": used_bytes(), "max": int(MAX_GB * 1e9), "keep_days": KEEP_DAYS})
        if path.startswith("/rec/file/") and path.endswith(".mp4"):
            rid = path[len("/rec/file/"):-4]
            if ID_RE.match(rid):
                return self.send_file(os.path.join(DIR, rid + ".mp4"))
        self.send_json({"ok": False}, 404)

    def send_file(self, p):
        if not os.path.isfile(p):
            return self.send_json({"ok": False}, 404)
        size = os.path.getsize(p)
        start_b, end_b = 0, size - 1
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start_b = int(m.group(1))
                if m.group(2):
                    end_b = min(int(m.group(2)), size - 1)
            else:
                start_b = max(0, size - int(m.group(2)))
            if start_b > end_b:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start_b}-{end_b}/{size}")
        else:
            self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end_b - start_b + 1))
        if "download" in (urllib.parse.urlparse(self.path).query or ""):
            self.send_header("Content-Disposition", f'attachment; filename="{os.path.basename(p)}"')
        self.end_headers()
        with open(p, "rb") as f:
            f.seek(start_b)
            left = end_b - start_b + 1
            try:
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass


def shutdown(*_):
    for name in list(active):
        stop(name)
    sys.exit(0)


def main():
    os.makedirs(DIR, exist_ok=True)
    signal.signal(signal.SIGTERM, shutdown)
    threading.Thread(target=cleanup, daemon=True).start()
    log(f"registrazioni sulla porta {PORT}, cartella {DIR}, massimo {MAX_GB} GB, {KEEP_DAYS} giorni")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
