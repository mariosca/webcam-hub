"""Client WebSocket minimo (solo libreria standard) per parlare con eufy-security-ws."""
import base64, json, os, socket, struct, urllib.parse

class EufyWS:
    def __init__(self, url="ws://127.0.0.1:3000", timeout=30):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {u.path or '/'} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                raise ConnectionError("eufy-security-ws ha chiuso la connessione")
            head += chunk
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError("risposta inattesa: " + head.split(b"\r\n")[0].decode())
        self.next_id = 0

    def _recv_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("connessione chiusa")
            buf += chunk
        return bytes(buf)

    def send(self, obj):
        data = json.dumps(obj).encode()
        head = bytearray([0x81])
        n = len(data)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126); head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127); head += struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(bytes(head) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        """Restituisce il prossimo messaggio JSON (gestisce frammenti, ping e close)."""
        payload = bytearray()
        while True:
            b1, b2 = self._recv_exact(2)
            op, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b2 & 0x80 else None
            data = self._recv_exact(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x8:
                raise ConnectionError("eufy-security-ws ha chiuso la connessione")
            if op == 0x9:                       # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x80 | len(data)]) + b"\0\0\0\0" + data)
                continue
            if op in (0x1, 0x2, 0x0):
                payload += data
                if b1 & 0x80:
                    return json.loads(payload)

    def command(self, command, **args):
        """Invia un comando e aspetta la sua risposta (gli eventi nel frattempo vengono scartati)."""
        self.next_id += 1
        mid = str(self.next_id)
        self.send({"messageId": mid, "command": command, **args})
        while True:
            msg = self.recv()
            if msg.get("type") == "result" and msg.get("messageId") == mid:
                if not msg.get("success"):
                    raise RuntimeError(f"{command}: {msg.get('errorCode')} {msg.get('message', '')}")
                return msg.get("result", {})

    def start(self, schema=21):
        first = self.recv()                    # messaggio "version"
        self.command("set_api_schema", schemaVersion=min(schema, first.get("maxSchemaVersion", schema)))
        return self.command("start_listening")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
