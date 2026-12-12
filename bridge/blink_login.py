"""Primo accesso a Blink (si fa una volta sola).

Chiede email, password e il codice che Blink manda per SMS o email, poi salva
il collegamento in /data/blink.json. Da li' in poi il ponte si collega da solo.
Uso: docker compose --profile blink run --rm blink python3 /bridge/blink_login.py
"""
import asyncio, getpass, os
from aiohttp import ClientSession
from blinkpy.blinkpy import Blink
from blinkpy.auth import Auth, BlinkTwoFARequiredError

FILE = "/data/blink.json"


async def main():
    user = os.environ.get("BLINK_USER") or input("Email Blink: ").strip()
    pwd = os.environ.get("BLINK_PASSWORD") or getpass.getpass("Password Blink: ")
    async with ClientSession() as session:
        blink = Blink(session=session)
        blink.auth = Auth({"username": user, "password": pwd}, no_prompt=True, session=session)
        try:
            ok = await blink.start()
        except BlinkTwoFARequiredError:
            print("Blink ti ha mandato un codice per SMS o email.", flush=True)
            code = input("Codice ricevuto da Blink: ").strip()
            ok = await blink.send_2fa_code(code)
        if not ok:
            print("ACCESSO NON RIUSCITO: controlla email, password e codice e riprova.")
            return
        await blink.save(FILE)
        print("ACCESSO RIUSCITO. Telecamere trovate:", ", ".join(blink.cameras.keys()) or "nessuna")


asyncio.run(main())
