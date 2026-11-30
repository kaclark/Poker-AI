"""Serve the built PWA behind the host's Caddy reverse proxy."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


class StaticHandler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      ".webmanifest": "application/manifest+json"}

    def end_headers(self):
        if urlsplit(self.path).path in ("/", "/index.html", "/sw.js"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()


if __name__ == "__main__":
    handler = partial(StaticHandler, directory="/site")
    ThreadingHTTPServer(("0.0.0.0", 7373), handler).serve_forever()
