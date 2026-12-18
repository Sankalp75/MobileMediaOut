"""
MobileMediaOut — PC media output -> phone speaker over WiFi (no Bluetooth).

    PC default output ──monitor──▶ ffmpeg ──PCM/WiFi──▶ phone browser ──▶ speaker

Deliberately tiny, modelled on MobileConsole's transport/security:
stdlib HTTP server + websockets, 6-digit connect code, verified-IP TTL,
rate limiting, LAN bind to the primary private IPv4 only.

Ports: HTTP 8000, WebSocket 8001 (clear of MobileConsole's 8888/8889).
Firewall: Fedora's firewalld blocks these by default — open once with
  sudo firewall-cmd --add-port=8000/tcp --add-port=8001/tcp
Audio source defaults to the default sink's
monitor; override with MOBILEMEDIA_AUDIO_SOURCE.
"""

import asyncio
import hmac
import json
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import websockets

PORT = 8000
WS_PORT = PORT + 1
CLIENT_DIR = Path(__file__).parent.parent / "client"

AUDIO_SOURCE = os.environ.get("MOBILEMEDIA_AUDIO_SOURCE", "@DEFAULT_MONITOR@")
RATE, CHANNELS, CHUNK_FRAMES = 48000, 2, 960          # 20 ms chunks
CHUNK_BYTES = CHUNK_FRAMES * CHANNELS * 2             # s16le stereo

CODE = "".join(secrets.choice("0123456789") for _ in range(6))
_verified = {}       # ip -> monotonic expiry (600 s, like MobileConsole)
_failures = {}       # ip -> [timestamps], 5 strikes / 5 min


def primary_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        a, b = (int(x) for x in ip.split(".")[:2])
        if a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def is_verified(ip):
    return _verified.get(ip, 0) > time.monotonic()


def check_code(ip, code):
    now = time.monotonic()
    _failures[ip] = [t for t in _failures.get(ip, []) if now - t < 300]
    if len(_failures[ip]) >= 5:
        return None  # rate-limited
    if hmac.compare_digest(code, CODE):
        _failures.pop(ip, None)
        _verified[ip] = now + 600
        return True
    _failures[ip].append(now)
    return False


# ─── HTTP ────────────────────────────────────────────────────────────

class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         f"default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         f"style-src 'self' 'unsafe-inline'; "
                         f"connect-src 'self' ws://*:* wss://*:*; frame-ancestors 'none'")
        super().end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/config":
            return self._json(200, {"wsPort": WS_PORT})
        if path.startswith("/api/verify/"):
            code = path.rsplit("/", 1)[-1]
            if len(code) != 6 or not code.isdigit():
                return self._json(400, {"valid": False, "error": "6-digit code required"})
            r = check_code(self.client_address[0], code)
            if r is None:
                return self._json(429, {"valid": False, "error": "Too many attempts, wait 5 min"})
            return self._json(200 if r else 401, {"valid": r, "wsPort": WS_PORT})
        if path == "/":
            self.path = "/index.html"
        super().do_GET()

    def _json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ─── AUDIO CAPTURE ───────────────────────────────────────────────────

def capture_command():
    if shutil.which("ffmpeg"):
        return ["ffmpeg", "-hide_banner", "-loglevel", "error",
                "-thread_queue_size", "512",
                "-f", "pulse", "-i", AUDIO_SOURCE,
                "-ac", str(CHANNELS), "-ar", str(RATE), "-f", "s16le", "-"]
    if shutil.which("parecord"):
        return ["parecord", f"--device={AUDIO_SOURCE}", "--format=s16le",
                f"--rate={RATE}", f"--channels={CHANNELS}"]
    return None


class AudioStreamer:
    """One capture process broadcast to all /audio clients; runs only
    while at least one client is connected. Slow clients are dropped."""

    def __init__(self):
        self._clients = set()
        self._proc = self._task = None
        self._lock = asyncio.Lock()

    async def add(self, ws):
        async with self._lock:
            self._clients.add(ws)
            if not self._task or self._task.done():
                self._task = asyncio.create_task(self._pump())

    async def remove(self, ws):
        async with self._lock:
            self._clients.discard(ws)
            if not self._clients:
                await self._stop()

    async def shutdown(self):
        async with self._lock:
            self._clients.clear()
            await self._stop()

    async def _stop(self):
        if self._task and self._task is not asyncio.current_task():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._proc:
            self._proc.terminate()
            self._proc = None

    async def _pump(self):
        cmd = capture_command()
        if not cmd:
            await self._send_text('{"type":"error","error":"Install ffmpeg (sudo dnf install ffmpeg)"}')
            return
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as e:
            await self._send_text(json.dumps(
                {"type": "error", "error": f"Capture failed: {e}"}))
            return
        print(f"🔊 Capturing {AUDIO_SOURCE} → phone(s)")
        try:
            while self._clients:
                try:
                    chunk = await self._proc.stdout.readexactly(CHUNK_BYTES)
                except asyncio.IncompleteReadError:
                    break
                dead = []
                for ws in list(self._clients):
                    try:
                        await asyncio.wait_for(ws.send(chunk), timeout=1)
                    except Exception:
                        dead.append(ws)
                for ws in dead:
                    self._clients.discard(ws)
        except asyncio.CancelledError:
            pass
        finally:
            if self._proc and self._proc.returncode is None:
                self._proc.terminate()
            self._proc = None
            print("🔇 Audio capture stopped")

    async def _send_text(self, text):
        for ws in list(self._clients):
            try:
                await ws.send(text)
            except Exception:
                pass


# ─── WEBSOCKET ───────────────────────────────────────────────────────

async def audio_handler(ws):
    if not is_verified(ws.remote_address[0]):
        await ws.close(1008, "Enter the 6-digit code first")
        return
    await streamer.add(ws)
    print(f"📱 Phone listening ({ws.remote_address[0]})")
    try:
        async for _ in ws:  # phone sends nothing on this socket
            pass
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        await streamer.remove(ws)
        print("📱 Phone stopped listening")


streamer = AudioStreamer()


async def main():
    bind = primary_lan_ip()
    httpd = ThreadingHTTPServer((bind, PORT), partial(Handler, directory=str(CLIENT_DIR)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print("📱 MobileMediaOut — PC audio → phone speaker (WiFi, no Bluetooth)", flush=True)
    print(f"🌐 On your phone open:  http://{bind}:{PORT}", flush=True)
    print(f"🔐 Connect code:        {CODE}", flush=True)
    print("   (phone and PC must be on the same WiFi; plain HTTP on LAN only)", flush=True)
    try:
        async with websockets.serve(audio_handler, bind, WS_PORT,
                                    ping_interval=20, ping_timeout=10):
            await asyncio.Future()
    except KeyboardInterrupt:
        pass
    finally:
        await streamer.shutdown()
        httpd.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
