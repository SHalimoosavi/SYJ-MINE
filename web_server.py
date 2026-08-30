#!/usr/bin/env python3
from __future__ import annotations
"""Dependency-free asyncio HTTP + WebSocket server for the SYJ control plane."""

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import struct
import time
import urllib.parse

from web_api import WebAPI

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(ROOT, "web")


class WebServer:
    def __init__(self, api=None, host="127.0.0.1", port=8080, static_dir=WEB_DIR,
                 telemetry_interval=1.0):
        self.api = api or WebAPI()
        self.host = host
        self.port = int(port)
        self.static_dir = static_dir
        self.telemetry_interval = max(.1, float(telemetry_interval))
        self.server = None
        self._tasks = set()
        self._writers = set()
        self._stopping = False

    async def start(self):
        if self.server is not None:
            return self.port
        self._stopping = False
        self.server = await asyncio.start_server(self._client, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def serve_forever(self):
        if self.server is None:
            await self.start()
        async with self.server:
            await self.server.serve_forever()

    async def stop(self):
        self._stopping = True
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for writer in list(self._writers):
            if not writer.is_closing():
                writer.close()
        if self._writers:
            await asyncio.gather(*(self._wait_closed(w) for w in list(self._writers)), return_exceptions=True)
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._writers.clear()

    @staticmethod
    async def _wait_closed(writer):
        try:
            await writer.wait_closed()
        except Exception:
            pass

    def _track(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _client(self, reader, writer):
        self._writers.add(writer)
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
            lines = raw.decode("latin1").split("\r\n")
            first = lines[0].split()
            if len(first) < 3:
                return
            method, target, _ = first
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            path = urllib.parse.urlsplit(target).path
            if method == "OPTIONS":
                await self._http(writer, 204, b"", "text/plain", extra={
                    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type,Authorization,X-SYJ-HMAC,X-SYJ-Request"})
                return
            if headers.get("upgrade", "").lower() == "websocket" and path == "/ws":
                await self._websocket(reader, writer, headers)
                return
            length = min(int(headers.get("content-length", "0") or 0), 1_000_000)
            body = await reader.readexactly(length) if length else b""
            if path.startswith("/api/"):
                if method == "GET":
                    data = await asyncio.to_thread(self.api.dispatch, "GET", path)
                elif method == "POST":
                    payload = json.loads(body.decode() or "{}")
                    envelope, authenticated = self._authenticate(headers, payload)
                    data = await asyncio.to_thread(self.api.dispatch, "POST", path, payload,
                                                   authenticated, envelope)
                else:
                    raise KeyError("METHOD_NOT_ALLOWED")
                await self._http(writer, 200, data, "application/json")
                return
            if method != "GET":
                raise KeyError("METHOD_NOT_ALLOWED")
            await self._static(writer, path)
        except (KeyError, FileNotFoundError):
            await self._http(writer, 404, {"error": "NOT_FOUND"}, "application/json")
        except PermissionError as exc:
            await self._http(writer, 403, {"error": str(exc)}, "application/json")
        except json.JSONDecodeError:
            await self._http(writer, 400, {"error": "INVALID_JSON"}, "application/json")
        except Exception as exc:
            await self._http(writer, 500, {"error": str(exc)}, "application/json")
        finally:
            self._writers.discard(writer)
            if not writer.is_closing():
                writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    def _authenticate(self, headers, payload):
        controller = getattr(self.api, "fleet_controller", None)
        secret = getattr(getattr(self.api, "authenticator", None), "secret", None)
        if secret is None:
            secret = getattr(getattr(controller, "_web_authenticator", None), "secret", None)
        envelope_raw = headers.get("x-syj-request", "")
        signature = headers.get("x-syj-hmac", "")
        bearer = headers.get("authorization", "")
        if bearer.startswith("Bearer ") and self.api.bearer_token:
            supplied = bearer[7:]
            if hmac.compare_digest(supplied, str(self.api.bearer_token)):
                self.api.audit("AUTH_ACCEPTED", mechanism="bearer")
                return None, True
        if not secret or not signature or not envelope_raw:
            self.api.audit("AUTH_REJECTED", reason="AUTHENTICATION_REQUIRED")
            return None, False
        try:
            envelope = json.loads(envelope_raw)
            if envelope.get("params") != payload:
                raise ValueError("HMAC_PARAMS_MISMATCH")
            from fleet_protocol import HMACAuthenticator
            auth = self.api.authenticator or HMACAuthenticator(secret)
            expected = auth.sign(envelope)
            if not hmac.compare_digest(signature, expected):
                raise ValueError("HMAC_SIGNATURE_INVALID")
            auth.verify(envelope)
            self.api.audit("AUTH_ACCEPTED", mechanism="hmac", method=envelope.get("method"))
            return envelope, True
        except Exception as exc:
            self.api.audit("AUTH_REJECTED", reason=str(exc))
            return None, False

    async def _http(self, writer, status, data, content_type, extra=None):
        if isinstance(data, bytes):
            body = data
        elif content_type == "application/json":
            body = json.dumps(data, separators=(",", ":"), default=str).encode()
        else:
            body = str(data).encode()
        reason = {200: "OK", 204: "No Content", 400: "Bad Request", 403: "Forbidden",
                  404: "Not Found", 500: "Internal Server Error"}.get(status, "OK")
        headers = {"Content-Type": content_type, "Content-Length": str(len(body)),
                   "Cache-Control": "no-store", "Connection": "close",
                   "Access-Control-Allow-Origin": "*"}
        if extra:
            headers.update(extra)
        raw = f"HTTP/1.1 {status} {reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
        writer.write(raw.encode() + body)
        await writer.drain()

    async def _static(self, writer, path):
        if path in ("", "/"):
            path = "/index.html"
        rel = urllib.parse.unquote(path.lstrip("/"))
        if rel.startswith("..") or "\\" in rel:
            raise FileNotFoundError()
        fp = os.path.join(self.static_dir, rel)
        if not os.path.isfile(fp):
            raise FileNotFoundError()
        with open(fp, "rb") as handle:
            body = handle.read()
        await self._http(writer, 200, body, mimetypes.guess_type(fp)[0] or "application/octet-stream")

    async def _read_ws_frame(self, reader):
        header = await reader.readexactly(2)
        b1, b2 = header
        opcode = b1 & 15
        masked = bool(b2 & 128)
        length = b2 & 127
        if length == 126:
            length = struct.unpack("!H", await reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", await reader.readexactly(8))[0]
        if length > 1_000_000:
            raise ValueError("WS_FRAME_TOO_LARGE")
        mask = await reader.readexactly(4) if masked else b""
        data = await reader.readexactly(length) if length else b""
        if masked:
            data = bytes(value ^ mask[i % 4] for i, value in enumerate(data))
        return opcode, data

    async def _ws_send(self, writer, data, opcode=1):
        if isinstance(data, str):
            data = data.encode()
        length = len(data)
        head = bytes([0x80 | opcode])
        if length < 126:
            head += bytes([length])
        elif length < 65536:
            head += bytes([126]) + struct.pack("!H", length)
        else:
            head += bytes([127]) + struct.pack("!Q", length)
        writer.write(head + data)
        await writer.drain()

    async def _websocket(self, reader, writer, headers):
        key = headers.get("sec-websocket-key")
        if not key:
            raise ValueError("WS_KEY_REQUIRED")
        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n").encode())
        await writer.drain()
        await self._ws_send(writer, json.dumps({"type": "hello", "version": "0.11.0-RC1"}))
        try:
            while not self._stopping:
                try:
                    opcode, data = await asyncio.wait_for(self._read_ws_frame(reader), self.telemetry_interval)
                    if opcode == 8:
                        break
                    if opcode == 9:
                        await self._ws_send(writer, data, 10)
                    elif opcode == 1 and data == b"ping":
                        await self._ws_send(writer, b"pong")
                except asyncio.TimeoutError:
                    await self._ws_send(writer, json.dumps({"type": "telemetry",
                                                            "data": self.api.get("/api/v1/telemetry")}))
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            if not writer.is_closing():
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass


def create_default_api():
    return WebAPI()


def main():
    parser = argparse.ArgumentParser(description="SYJ Mining Platform web control plane")
    parser.add_argument("--host", default=os.getenv("SYJ_WEB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("SYJ_WEB_PORT", "8080")))
    args = parser.parse_args()

    async def run():
        server = WebServer(create_default_api(), args.host, args.port)
        port = await server.start()
        print(f"SYJ Web Control Plane v0.11.0-RC1: http://{args.host}:{port}", flush=True)
        try:
            await server.serve_forever()
        finally:
            await server.stop()

    asyncio.run(run())


if __name__ == "__main__":
    main()
