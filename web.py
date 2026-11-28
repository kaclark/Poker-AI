"""Local browser poker table. Run with ``uv run web.py``."""

from __future__ import annotations

import argparse
from copy import deepcopy
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import secrets
import ssl
import threading
import time
from urllib.parse import urlsplit
import webbrowser

from poker import MAX_BET, STARTING_CHIPS, opponent_label, play_table, table_opponents
from train import ROOT, load_network, network_policy

WEB_ROOT = ROOT / "web"


def available_models() -> dict[str, Path]:
    return {str(path.relative_to(ROOT)): path for path in
            sorted((*ROOT.glob("*.pkl"), *ROOT.glob("models/*.pkl")))
            if path.resolve().is_relative_to(ROOT)}


def load_policy(name: str):
    models = available_models()
    if name not in models:
        raise ValueError("Choose one of the available models.")
    return network_policy(load_network(models[name]))


class HandCancelled(Exception):
    pass


class GameSession:
    """Server-owned bankroll and hidden cards for one browser session."""

    def __init__(self, policy_loader=load_policy, pace: float = 0.25):
        self.lock = threading.RLock()
        self.policy_loader = policy_loader
        self.pace = pace
        self.seed_base = secrets.randbelow(100_000_000)
        self.revision = 0
        self.turn_counter = 0
        self.generation = 0
        self.choices = queue.Queue()
        self.last_seen = time.monotonic()
        self.state = {}
        self.reset()

    def snapshot(self):
        with self.lock:
            return deepcopy({**self.state, "revision": self.revision})

    def reset(self):
        with self.lock:
            if self.state.get("phase") in ("playing", "decision"):
                raise ValueError("Finish this hand before starting a new game.")
            self.generation += 1
            count = self.state.get("opponent_count", 1)
            difficulty = self.state.get("difficulty", "hard")
            model = self.state.get("model", "")
            self.state = {"phase": "ready", "balance": STARTING_CHIPS, "hands": 0,
                          "model": model, "opponent_count": count, "difficulty": difficulty,
                          "opponents": self.empty_opponents(count), "pot": 0, "board": [], "human_hole": [],
                          "model_hole": [], "street": "Ready to play", "legal": [],
                          "to_call": 0, "min_bet": 2, "max_bet": MAX_BET,
                          "turn_id": self.turn_counter, "history": [], "result": None, "error": None,
                          "human_folded": False, "raise_disabled_reason": None}
            self.revision += 1

    @staticmethod
    def empty_opponents(count):
        return [{"actor": actor, "label": opponent_label(actor, count), "cards": [],
                 "folded": False, "all_in": False} for actor in [0, *range(2, count + 1)]]

    def deal(self, model: str, opponent_count: int = 1, difficulty: str = "hard"):
        with self.lock:
            if self.state["phase"] in ("playing", "decision"):
                raise ValueError("A hand is already in progress.")
            if self.state["balance"] == 0:
                raise ValueError("Game over. Start a new $200 game to play again.")
            policy = self.policy_loader(model)
            seed = self.seed_base + self.state["hands"] + 1
            opponents = table_opponents(policy, opponent_count, difficulty, seed)
            starting_chips = self.state["balance"]
            self.generation += 1
            self.choices = queue.Queue()
            self.state.update(phase="playing", model=model, pot=0, board=[], human_hole=[],
                              model_hole=[], street="Dealing", legal=[], result=None,
                              error=None, history=[], turn_id=self.turn_counter, human_folded=False,
                              opponent_count=opponent_count, difficulty=difficulty,
                              opponents=self.empty_opponents(opponent_count))
            self.state["hands"] += 1
            self.revision += 1
            thread = threading.Thread(target=self._run, args=(opponents, seed, starting_chips,
                                      self.generation, self.choices), daemon=True)
            thread.start()

    def _run(self, opponents, seed: int, starting_chips: int, generation: int, choices):
        def check_generation():
            if generation != self.generation:
                raise HandCancelled

        def send(event):
            with self.lock:
                check_generation()
                state = self.state
                kind = event["kind"]
                if kind == "start":
                    state.update(human_hole=event["opponent_hole"], model_hole=[None, None],
                                 pot=event["pot"], balance=starting_chips - 1)
                    for opponent in state["opponents"]:
                        opponent["cards"] = [None, None]
                    state["history"].append(f"All {state['opponent_count'] + 1} players ante $1.")
                elif kind == "street":
                    state.update(board=event["board"], pot=event["pot"],
                                 street=("Preflop", "Flop", "Turn", "River")[event["street"]])
                    state["history"].append(f"— {state['street']} —")
                elif kind == "turn":
                    state.update(phase="playing", legal=[])
                    if event["actor"] == 1:
                        state.update(to_call=event["to_call"], min_bet=event["min_bet"], max_bet=event["max_bet"],
                                     raise_disabled_reason=event["raise_disabled_reason"])
                elif kind == "action":
                    state["pot"] = event["pot"]
                    actor = opponent_label(event["actor"], state["opponent_count"])
                    if event["actor"] == 1:
                        state["balance"] -= event["amount"]
                        state["human_folded"] = event["action"] == "fold"
                    else:
                        opponent = next(item for item in state["opponents"] if item["actor"] == event["actor"])
                        opponent.update(folded=event["action"] == "fold", all_in=event["all_in"])
                    amount = f" ${event['amount']}" if event["amount"] else ""
                    state["history"].append(f"{actor}: {event['action']}{amount}. Pot ${state['pot']}.")
                elif kind == "end":
                    balance = starting_chips - event["result"]
                    title, detail = event["title"], event["detail"]
                    for opponent in state["opponents"]:
                        if opponent["actor"] in event["revealed"]:
                            opponent["cards"] = event["revealed"][opponent["actor"]]
                    state["model_hole"] = state["opponents"][0]["cards"]
                    state.update(balance=balance, phase="gameover" if balance == 0 else "finished", legal=[],
                                 result={"title": title, "net": -event["result"], "detail": detail,
                                         "winner": event["winner"], "winners": event["winners"]})
                    state["history"].append(f"{title}. Your net: ${-event['result']:+d}.")
                self.revision += 1
            if kind in ("street", "action") and self.pace and not self.state["human_folded"]:
                time.sleep(self.pace)

        def human_policy(_features, legal):
            with self.lock:
                check_generation()
                self.state.update(phase="decision", legal=legal)
                self.turn_counter += 1
                self.state["turn_id"] = self.turn_counter
                self.revision += 1
            choice = choices.get(timeout=900)
            with self.lock:
                check_generation()
            return choice

        try:
            play_table(opponents, human_policy, seed, starting_chips, on_event=send)
        except HandCancelled:
            pass
        except Exception as error:
            with self.lock:
                if generation == self.generation:
                    message = "Hand expired. Your chips were returned; deal again." if isinstance(error, queue.Empty) else str(error)
                    self.state.update(phase="finished", balance=starting_chips, legal=[], error=message)
                    self.revision += 1

    def act(self, action: str, amount, turn_id):
        with self.lock:
            state = self.state
            if state["phase"] != "decision" or type(turn_id) is not int or turn_id != state["turn_id"]:
                raise ValueError("That turn is no longer available.")
            if action not in state["legal"]:
                raise ValueError("Choose a legal action.")
            choice = action
            if action == "raise":
                if type(amount) is not int or not state["min_bet"] <= amount <= state["max_bet"]:
                    raise ValueError(f"Bet a whole amount from ${state['min_bet']} to ${state['max_bet']}.")
                choice = (action, amount)
            state.update(phase="playing", legal=[])
            self.revision += 1
            self.choices.put(choice)

    def close(self):
        with self.lock:
            self.generation += 1
            self.choices.put("call")


class PokerServer(ThreadingHTTPServer):
    def __init__(self, address):
        super().__init__(address, PokerHandler)
        self.sessions: dict[str, GameSession] = {}
        self.sessions_lock = threading.Lock()

    def server_close(self):
        with self.sessions_lock:
            for session in self.sessions.values():
                session.close()
        super().server_close()


class PokerHandler(BaseHTTPRequestHandler):
    def send_body(self, body, status=HTTPStatus.OK, content_type="application/json", cookie=None):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'")
        if cookie:
            secure = "; Secure" if isinstance(self.connection, ssl.SSLSocket) else ""
            self.send_header("Set-Cookie", f"poker_session={cookie}; Path=/; HttpOnly; SameSite=Strict{secure}")
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        host = self.headers.get("Host", "")
        port = self.server.server_port
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def session(self):
        cookies = SimpleCookie()
        cookies.load(self.headers.get("Cookie", ""))
        token = cookies["poker_session"].value if "poker_session" in cookies else ""
        with self.server.sessions_lock:
            for expired in [key for key, value in self.server.sessions.items()
                            if time.monotonic() - value.last_seen > 3600]:
                self.server.sessions.pop(expired).close()
            new_token = None
            if token not in self.server.sessions:
                if len(self.server.sessions) >= 128:
                    raise ValueError("Too many open sessions. Close an old session and try later.")
                token = secrets.token_urlsafe(32)
                new_token = token
                self.server.sessions[token] = GameSession()
            game = self.server.sessions[token]
            game.last_seen = time.monotonic()
        return game, new_token

    def do_GET(self):
        if not self.valid_host():
            self.send_body({"error": "Use the local server address."}, HTTPStatus.FORBIDDEN)
            return
        path = urlsplit(self.path).path
        if path == "/api/state":
            try:
                game, cookie = self.session()
                self.send_body({**game.snapshot(), "models": list(available_models())}, cookie=cookie)
            except ValueError as error:
                self.send_body({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            return
        files = {"/": ("index.html", "text/html; charset=utf-8"),
                 "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                 "/style.css": ("style.css", "text/css; charset=utf-8")}
        if path not in files:
            self.send_body({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return
        filename, mime = files[path]
        self.send_body((WEB_ROOT / filename).read_bytes(), content_type=mime)

    def do_POST(self):
        scheme = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
        origin = self.headers.get("Origin")
        if not self.valid_host() or (origin is not None and origin != f"{scheme}://{self.headers.get('Host')}"):
            self.send_body({"error": "Use the local poker page to play."}, HTTPStatus.FORBIDDEN)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096 or self.headers.get_content_type() != "application/json":
                raise ValueError("Send a small JSON request.")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError("Send a JSON object.")
            game, cookie = self.session()
            if self.path == "/api/deal":
                model = body.get("model")
                if not isinstance(model, str):
                    raise ValueError("Choose a model.")
                game.deal(model, body.get("opponent_count", 1), body.get("difficulty", "hard"))
            elif self.path == "/api/action":
                game.act(body.get("action"), body.get("amount"), body.get("turn_id"))
            elif self.path == "/api/reset":
                game.reset()
            else:
                self.send_body({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            self.send_body({**game.snapshot(), "models": list(available_models())}, cookie=cookie)
        except (ValueError, TypeError) as error:
            self.send_body({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    def log_message(self, _format, *_args):
        pass


def main():
    parser = argparse.ArgumentParser(description="Play Poker-AI in your browser")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--open", action="store_true", help="open the table in your default browser")
    parser.add_argument("--certfile", type=Path, help="TLS certificate for optional local HTTPS")
    parser.add_argument("--keyfile", type=Path, help="TLS private key for optional local HTTPS")
    args = parser.parse_args()
    if bool(args.certfile) != bool(args.keyfile):
        parser.error("Provide both --certfile and --keyfile for HTTPS")
    server = PokerServer(("127.0.0.1", args.port))
    scheme = "http"
    if args.certfile:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(args.certfile, args.keyfile)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"
    url = f"{scheme}://127.0.0.1:{server.server_port}"
    print(f"Poker-AI: {url}\nEach browser session starts with ${STARTING_CHIPS}. Ctrl+C to stop.", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
