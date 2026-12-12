"""Ponte Blink -> go2rtc.

Usa il collegamento salvato da blink_login.py. Aggiunge ogni telecamera a go2rtc
come "Blink_<nome>"; nella griglia si vede l'ultima foto, e la diretta parte
solo quando la tocchi (Blink la concede per pochi minuti per volta).
"""
import asyncio, email.utils, json, os, re, sys, time, urllib.parse
from aiohttp import ClientSession, web
from blinkpy.blinkpy import Blink
from blinkpy.auth import Auth
from blinkpy.helpers.util import json_load
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify

FILE = os.environ.get("BLINK_FILE", "/data/blink.json")
GO2RTC = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
PORT = int(os.environ.get("BLINK_BRIDGE_PORT", "8093"))
REFRESH_EVERY = 300               # senza notifiche: aggiornamento ogni 5 minuti
CHECK_EVERY = 60                  # controllo dei nuovi video di movimento

blink = None
pictures = {}                    # nome stream -> (jpeg, quando e' cambiata)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def stream_name(name):
    return "Blink_" + (re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "telecamera")


def camera_by_stream(sname):
    for name, cam in blink.cameras.items():
        if stream_name(name) == sname:
            return cam
    return None


async def ensure_streams(session):
    async with session.get(GO2RTC + "/api/streams") as r:
        existing = await r.json(content_type=None)
    for name in blink.cameras.keys():
        sname = stream_name(name)
        src = f"ffmpeg:http://127.0.0.1:{PORT}/blink/{urllib.parse.quote(sname)}#video=copy#audio=opus"
        current = [p.get("url") for p in (existing.get(sname) or {}).get("producers") or []]
        if current != [src]:
            async with session.patch(GO2RTC + "/api/streams", params={"name": sname, "src": src}):
                pass
            log("aggiunta a go2rtc:", sname)


def update_pictures():
    for name, cam in blink.cameras.items():
        img = cam.image_from_cache
        sname = stream_name(name)
        if img and (sname not in pictures or pictures[sname][0] != img):
            pictures[sname] = (img, time.time())


async def refresh_loop(session):
    # refresh() normale (senza forzare): Blink scarica la foto solo se e' cambiata e
    # segnala i nuovi video di movimento comparsi dall'ultimo controllo.
    first = True
    while True:
        try:
            await blink.refresh()
            update_pictures()
            if not first and notify.MOTION:
                for cam in [c for c in blink.cameras.values() if c.motion_detected]:
                    entry = pictures.get(stream_name(cam.name))
                    await asyncio.to_thread(notify.send, "Movimento rilevato", cam.name,
                                            entry[0] if entry else None, key="motion:blink:" + cam.name, log=print)
            first = False
            await blink.save(FILE)                 # salva i token rinnovati
            await ensure_streams(session)
        except Exception as e:
            log("errore:", e)
        await asyncio.sleep(CHECK_EVERY if notify.enabled() and notify.MOTION else REFRESH_EVERY)


async def snap(request):
    entry = pictures.get(request.match_info["name"])
    if not entry:
        raise web.HTTPNotFound()
    pic, changed = entry
    return web.Response(body=pic, content_type="image/jpeg",
                        headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-cache",
                                 "Access-Control-Expose-Headers": "Last-Modified",
                                 "Last-Modified": email.utils.formatdate(changed, usegmt=True)})


async def live(request):
    if request.remote not in ("127.0.0.1", "::1"):
        raise web.HTTPForbidden()
    cam = camera_by_stream(request.match_info["name"])
    if not cam:
        raise web.HTTPNotFound()
    resp = web.StreamResponse(headers={"Content-Type": "video/mp2t"})
    await resp.prepare(request)
    log("diretta avviata:", cam.name)
    try:
        async with cam.liveview() as stream:
            async for chunk in stream.iter_mpegts():
                await resp.write(chunk)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    except Exception as e:
        log("diretta interrotta:", cam.name, e)
    log("diretta fermata:", cam.name)
    return resp


async def main():
    global blink
    while not os.path.exists(FILE):
        log("Blink non ancora collegato: esegui blink_login.py (vedi README). Riprovo tra un minuto.")
        await asyncio.sleep(60)
    session = ClientSession()
    blink = Blink(session=session)
    blink.auth = Auth(await json_load(FILE), no_prompt=True, session=session)
    if not await blink.start():
        log("Accesso a Blink non riuscito: ripeti blink_login.py")
        await asyncio.sleep(3600)
        return
    update_pictures()
    log("telecamere Blink:", ", ".join(blink.cameras.keys()) or "nessuna")
    app = web.Application()
    app.router.add_get("/snap/{name}", snap)
    app.router.add_get("/blink/{name}", live)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log(f"ponte Blink in ascolto sulla porta {PORT}")
    await refresh_loop(session)


if __name__ == "__main__":
    asyncio.run(main())
