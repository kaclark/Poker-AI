"""HTTP API and static files behind the host Caddy reverse proxy."""

from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from multiplayer import Arena, GameError, SESSION_SECONDS

SITE = Path(os.environ.get("POKER_SITE", "/site")).resolve()
ARENA = Arena(os.environ.get("POKER_DB", "/data/poker.db"), SITE)
TABLE_ROUTE = re.compile(r"/api/tables/([A-Za-z0-9_-]+)(?:/(join|leave|start|action))?\Z")


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      ".webmanifest": "application/manifest+json"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE), **kwargs)

    def end_headers(self):
        if urlsplit(self.path).path in ("/", "/index.html", "/arena.html", "/sw.js"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _json(self, value, status=200, cookie=None):
        data = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if cookie is not None:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            self.send_header("Set-Cookie", f"poker_session={cookie}; Path=/; HttpOnly; SameSite=Lax{secure}")
        self.end_headers()
        self.wfile.write(data)

    def _token(self):
        try:
            cookie = SimpleCookie()
            cookie.load(self.headers.get("Cookie", ""))
            return cookie["poker_session"].value if "poker_session" in cookie else ""
        except Exception:
            return ""

    def _user(self):
        return ARENA.authenticate(self._token())

    def _body(self):
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise GameError("Send JSON requests.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, json.JSONDecodeError):
            raise GameError("Invalid JSON request.") from None

    def _dispatch_get(self, path):
        if path == "/api/me":
            user_id = self._user()
            return {"user": ARENA.me(user_id), "table_id": ARENA.my_table(user_id)}
        if path == "/api/tables":
            self._user()
            return {"tables": ARENA.list_tables(), "models": list(ARENA.models)}
        if path == "/api/leaderboard":
            self._user()
            return {"players": ARENA.leaderboard()}
        if path == "/api/bugs":
            return {"reports": ARENA.my_bugs(self._user())}
        match = TABLE_ROUTE.fullmatch(path)
        if match and not match[2]:
            user_id = self._user()
            with ARENA.lock:
                return ARENA.table(match[1]).snapshot(user_id)
        raise GameError("API route not found.", 404)

    def _dispatch_post(self, path, data):
        if path == "/api/register":
            token, user = ARENA.register(data.get("username"), data.get("password"))
            return {"user": user}, 201, f"{token}; Max-Age={SESSION_SECONDS}"
        if path == "/api/login":
            token, user = ARENA.login(data.get("username"), data.get("password"))
            return {"user": user}, 200, f"{token}; Max-Age={SESSION_SECONDS}"
        if path == "/api/logout":
            token = self._token()
            if token:
                ARENA.logout(token)
            return {"ok": True}, 200, "deleted; Max-Age=0"
        user_id = self._user()
        if path == "/api/tables":
            return ARENA.create_table(user_id, data.get("name"), data.get("ai_count"),
                                      data.get("model"), data.get("difficulty")), 201, None
        if path == "/api/bugs":
            return ARENA.report_bug(user_id, data.get("subject"), data.get("description"),
                                    data.get("table_id")), 201, None
        match = TABLE_ROUTE.fullmatch(path)
        if match and match[2]:
            table_id, command = match.groups()
            if command == "join":
                return ARENA.join(table_id, user_id), 200, None
            if command == "leave":
                return ARENA.leave(table_id, user_id), 200, None
            with ARENA.lock:
                table = ARENA.table(table_id)
                if command == "start":
                    table.start(user_id)
                elif command == "action":
                    table.action(user_id, data.get("action"), data.get("amount"), data.get("turn_id"))
                return table.snapshot(user_id), 200, None
        raise GameError("API route not found.", 404)

    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            return super().do_GET()
        try:
            self._json(self._dispatch_get(path))
        except GameError as error:
            self._json({"error": str(error)}, error.status)

    def do_POST(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            return self._json({"error": "API route not found."}, 404)
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            return self._json({"error": "Cross-origin requests are not allowed."}, 403)
        try:
            value, status, cookie = self._dispatch_post(path, self._body())
            self._json(value, status, cookie)
        except GameError as error:
            self._json({"error": str(error)}, error.status)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("POKER_PORT", "7373"))), Handler).serve_forever()
