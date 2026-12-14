#!/usr/bin/env python3
"""Local static server for development and E2E tests.

Serves the repository root (so /app/ is the PWA, /tools/ and /build-cache/ are for
build scripts). Sends the same hardening headers we recommend for production.
"""
import argparse
import functools
import http.server
import pathlib
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
ALLOWED_DIRS = ("app", "build-cache", "tests/fixtures")
ALLOWED_FILES = ("tools/embed.html",)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(self), geolocation=(), microphone=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".wasm": "application/wasm",
        ".json": "application/json",
        ".webmanifest": "application/manifest+json",
        ".onnx": "application/octet-stream",
        ".svg": "image/svg+xml",
    }

    def send_head(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/app/")
            self.end_headers()
            return None
        root = pathlib.Path(self.directory).resolve()
        try:
            file = pathlib.Path(self.translate_path(self.path)).resolve().relative_to(root)
        except (OSError, RuntimeError, ValueError):
            self.send_error(404)
            return None
        if file.as_posix() not in ALLOWED_FILES and not any(
            file.is_relative_to(folder) for folder in ALLOWED_DIRS
        ):
            self.send_error(404)
            return None
        return super().send_head()

    def list_directory(self, path):  # no directory listings
        self.send_error(404)
        return None

    def end_headers(self):
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        if self.path.endswith("sw.js"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return  # client aborted a download (normal for browsers)
        super().handle_error(request, client_address)


def start(port: int = 0):
    handler = functools.partial(Handler, directory=str(ROOT))
    srv = Server(("127.0.0.1", port), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    s = start(a.port)
    print(f"http://127.0.0.1:{s.server_address[1]}/app/")
    threading.Event().wait()
