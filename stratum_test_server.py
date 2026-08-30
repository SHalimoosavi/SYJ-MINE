from __future__ import annotations
import json, socket, threading, time


class MockStratumServer:
    """Deterministic local Stratum v1 server for integration tests; never connects to a public pool."""

    def __init__(self, jobs=None, tls=False):
        self.jobs = list(jobs or [])
        self.tls = tls
        self.sock = None
        self.port = None
        self.thread = None
        self.stop_event = threading.Event()
        self.received = []
        self.connections = 0
        self._clients = []

    def start(self):
        if self.tls:
            raise RuntimeError(
                "MockStratumServer TLS requires caller-supplied certificate material"
            )
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True, name="syj-mock-stratum")
        self.thread.start()
        return self.port

    def _send(self, f, obj):
        f.write((json.dumps(obj, separators=(",", ":")) + "\n").encode())
        f.flush()

    def _serve(self):
        while not self.stop_event.is_set():
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            self._clients.append(c)
            threading.Thread(
                target=self._client, args=(c,), daemon=True, name="syj-mock-stratum-client"
            ).start()

    def _client(self, c):
        with c:
            f = c.makefile("rwb")
            try:
                while not self.stop_event.is_set():
                    line = f.readline()
                    if not line:
                        return
                    x = json.loads(line)
                    self.received.append(x)
                    m = x.get("method")
                    if m == "mining.subscribe":
                        self._send(f, {"id": x["id"], "result": [[], "session"], "error": None})
                    elif m == "mining.authorize":
                        self._send(f, {"id": x["id"], "result": True, "error": None})
                        self._send(f, {"method": "mining.set_difficulty", "params": [1]})
                        for job in self.jobs:
                            self._send(f, job)
                    elif m == "mining.submit":
                        self._send(f, {"id": x["id"], "result": {"status": "OK"}, "error": None})
            except (OSError, ValueError, ConnectionError):
                return

    def wait_for_method(self, method, timeout=2):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if any(x.get("method") == method for x in self.received):
                return True
            time.sleep(0.01)
        return False

    def stop(self):
        self.stop_event.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        for c in list(self._clients):
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(2)
