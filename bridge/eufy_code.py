"""Invia a Eufy il codice di verifica arrivato per email.
Uso: python3 eufy_code.py 123456
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eufy_ws import EufyWS

ws = EufyWS(os.environ.get("EUFY_WS_URL", "ws://127.0.0.1:3000"))
ws.start()
ws.command("driver.set_verify_code", verifyCode=sys.argv[1])
print("Codice inviato. Controlla tra poco: docker logs webcam-hub-eufy")
ws.close()
