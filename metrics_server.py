from __future__ import annotations

"""Lightweight HTTP metrics server with deterministic shutdown."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

from telemetry_exporter import TelemetryExporter


class _MetricsHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class MetricsServer:
    def __init__(self, exporter: TelemetryExporter, host="127.0.0.1", port=0, path="/metrics"):
        self.exporter = exporter
        self.host = host
        self.port = int(port)
        self.path = path if path.startswith("/") else "/" + path
        self.httpd = None
        self._thread = None
        self._lock = threading.RLock()

    def start(self) -> int:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.port
            exporter = self.exporter
            path = self.path

            class Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, *_args):
                    return

                def do_GET(self):
                    if self.path.split("?", 1)[0] == path:
                        body = exporter.prometheus().encode("utf-8")
                        content_type = "text/plain; version=0.0.4; charset=utf-8"
                    elif self.path.split("?", 1)[0] == "/metrics.json":
                        body = exporter.json().encode("utf-8")
                        content_type = "application/json"
                    elif self.path.split("?", 1)[0] == "/health":
                        body = b'{"status":"ok"}'
                        content_type = "application/json"
                    else:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass

            self.httpd = _MetricsHTTPServer((self.host, self.port), Handler)
            self.httpd.timeout = 0.25
            self.port = self.httpd.server_address[1]
            self._thread = threading.Thread(
                target=self.httpd.serve_forever,
                kwargs={"poll_interval": 0.1},
                daemon=True,
                name="syj-metrics-server",
            )
            self._thread.start()
            return self.port

    def stop(self, timeout=3.0) -> None:
        with self._lock:
            server, thread = self.httpd, self._thread
            self.httpd = None
            self._thread = None
        if server is not None:
            try:
                server.shutdown()
            finally:
                server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0.1, float(timeout)))

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())
