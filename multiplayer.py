"""Persistent server-owned tables and play-money accounts."""

from hashlib import sha256, scrypt
import json
from pathlib import Path
import re
import secrets
import sqlite3
from threading import RLock
from time import time

from model_io import load_export, network_policy
from poker import MAX_BET, STARTING_CHIPS, table_events, table_opponents

SESSION_SECONDS = 30 * 24 * 60 * 60
TURN_SECONDS = 90
USERNAME = re.compile(r"[A-Za-z0-9_]{3,20}\Z")


class GameError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Arena:
    def __init__(self, database, site):
        self.lock = RLock()
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                winnings INTEGER NOT NULL DEFAULT 0, hands INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS results (
                table_id TEXT NOT NULL, hand_no INTEGER NOT NULL,
                user_id INTEGER NOT NULL REFERENCES users(id), net INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (table_id, hand_no, user_id)
            );
            CREATE TABLE IF NOT EXISTS bug_reports (
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                table_id TEXT, subject TEXT NOT NULL, description TEXT NOT NULL,
                created_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open'
            );
            CREATE TABLE IF NOT EXISTS tables (
                id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL, ai_count INTEGER NOT NULL,
                model TEXT NOT NULL, difficulty TEXT NOT NULL,
                state_json TEXT NOT NULL, updated_at INTEGER NOT NULL
            );
        """)
        self.tables = {}
        site = Path(site)
        manifest = json.loads((site / "manifest.json").read_text())
        self.model_data = {item["name"]: json.loads((site / item["url"]).read_text())
                           for item in manifest["models"]}
        self.models = {name: load_export(data) for name, data in self.model_data.items()}
        for row in self.db.execute("SELECT * FROM tables"):
            table = Table.from_record(row, self)
            self.tables[table.id] = table

    def save_table(self, table):
        """Store a complete table checkpoint after each change."""
        with self.lock:
            self.db.execute(
                "INSERT INTO tables VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET owner_id=excluded.owner_id, name=excluded.name, "
                "ai_count=excluded.ai_count, model=excluded.model, difficulty=excluded.difficulty, "
                "state_json=excluded.state_json, updated_at=excluded.updated_at",
                (table.id, table.owner_id, table.name, table.ai_count, table.model,
                 table.difficulty, json.dumps(table.checkpoint()), int(time())))
            self.db.commit()

    @staticmethod
    def public_user(row):
        return {"id": row["id"], "username": row["username"],
                "winnings": row["winnings"], "hands": row["hands"]}

    def register(self, username, password):
        if not isinstance(username, str) or not USERNAME.fullmatch(username):
            raise GameError("Use 3–20 letters, numbers, or underscores for your username.")
        if not isinstance(password, str) or not 10 <= len(password) <= 128:
            raise GameError("Use a password between 10 and 128 characters.")
        salt = secrets.token_bytes(16)
        digest = scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
        with self.lock:
            try:
                cursor = self.db.execute("INSERT INTO users (username, salt, password_hash) VALUES (?, ?, ?)",
                                         (username, salt, digest))
                self.db.commit()
            except sqlite3.IntegrityError:
                raise GameError("That username is taken.") from None
            return self._session(cursor.lastrowid)

    def login(self, username, password):
        if not isinstance(username, str) or len(username) > 100:
            raise GameError("Invalid username or password.", 401)
        with self.lock:
            row = self.db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            # Perform a hash even for unknown users to reduce username probing.
            salt = row["salt"] if row else b"\0" * 16
            digest = scrypt((password if isinstance(password, str) else "").encode(),
                            salt=salt, n=2**14, r=8, p=1)
            if not row or not secrets.compare_digest(digest, row["password_hash"]):
                raise GameError("Invalid username or password.", 401)
            return self._session(row["id"])

    def _session(self, user_id):
        token = secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                        (sha256(token.encode()).hexdigest(), user_id, int(time()) + SESSION_SECONDS))
        self.db.commit()
        return token, self.me(user_id)

    def authenticate(self, token):
        if not token:
            raise GameError("Sign in to continue.", 401)
        with self.lock:
            row = self.db.execute("SELECT user_id FROM sessions WHERE token_hash = ? AND expires > ?",
                                  (sha256(token.encode()).hexdigest(), int(time()))).fetchone()
            if not row:
                raise GameError("Your session has expired. Sign in again.", 401)
            return row["user_id"]

    def logout(self, token):
        with self.lock:
            self.db.execute("DELETE FROM sessions WHERE token_hash = ?",
                            (sha256(token.encode()).hexdigest(),))
            self.db.commit()

    def me(self, user_id):
        with self.lock:
            return self.public_user(self.db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())

    def leaderboard(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM users ORDER BY winnings DESC, hands DESC, username LIMIT 20").fetchall()
            return [self.public_user(row) for row in rows]

    def create_table(self, user_id, name, ai_count, model, difficulty):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
            raise GameError("Give the table a name of up to 40 characters.")
        if type(ai_count) is not int or not 0 <= ai_count <= 6:
            raise GameError("Choose 0–6 AI players.")
        if not isinstance(model, str) or model not in self.models or difficulty not in ("easy", "normal", "hard"):
            raise GameError("Choose an available model and difficulty.")
        with self.lock:
            if any(user_id in table.humans for table in self.tables.values()):
                raise GameError("Leave your current table first.")
            table = Table(secrets.token_urlsafe(8), name.strip(), user_id, ai_count, model,
                          difficulty, self.models[model], self, self.model_data[model])
            self.tables[table.id] = table
            self.save_table(table)
            return table.snapshot(user_id)

    def table(self, table_id):
        table = self.tables.get(table_id)
        if not table:
            raise GameError("Table not found.", 404)
        return table

    def list_tables(self):
        with self.lock:
            return [table.summary() for table in self.tables.values()]

    def my_table(self, user_id):
        with self.lock:
            return next((table.id for table in self.tables.values() if user_id in table.humans), None)

    def join(self, table_id, user_id):
        with self.lock:
            if any(user_id in table.humans for table in self.tables.values()):
                raise GameError("Leave your current table first.")
            table = self.table(table_id)
            table.join(user_id)
            self.save_table(table)
            return table.snapshot(user_id)

    def leave(self, table_id, user_id):
        with self.lock:
            table = self.table(table_id)
            table.leave(user_id)
            if not table.humans:
                self.db.execute("DELETE FROM tables WHERE id = ?", (table_id,))
                self.db.commit()
                del self.tables[table_id]
            else:
                self.save_table(table)
            return {"left": True}

    def settle(self, table_id, hand_no, nets):
        with self.lock:
            now = int(time())
            for user_id, net in nets.items():
                cursor = self.db.execute(
                    "INSERT OR IGNORE INTO results VALUES (?, ?, ?, ?, ?)",
                    (table_id, hand_no, user_id, net, now))
                if cursor.rowcount:
                    self.db.execute("UPDATE users SET winnings = winnings + ?, hands = hands + 1 WHERE id = ?",
                                    (net, user_id))
            self.db.commit()

    def report_bug(self, user_id, subject, description, table_id=None):
        if not isinstance(subject, str) or not 3 <= len(subject.strip()) <= 100:
            raise GameError("Use a subject between 3 and 100 characters.")
        if not isinstance(description, str) or not 10 <= len(description.strip()) <= 4000:
            raise GameError("Describe the bug in 10–4000 characters.")
        with self.lock:
            table_id = table_id if isinstance(table_id, str) and table_id in self.tables else None
            cursor = self.db.execute(
                "INSERT INTO bug_reports (user_id, table_id, subject, description, created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, table_id, subject.strip(), description.strip(), int(time())))
            self.db.commit()
            return {"id": cursor.lastrowid, "status": "open"}

    def my_bugs(self, user_id):
        with self.lock:
            rows = self.db.execute("SELECT id, table_id, subject, description, created_at, status "
                                   "FROM bug_reports WHERE user_id = ? ORDER BY id DESC LIMIT 50",
                                   (user_id,)).fetchall()
            return [dict(row) for row in rows]

class Table:
    def __init__(self, table_id, name, owner_id, ai_count, model, difficulty, network, arena,
                 model_data):
        self.id, self.name, self.owner_id = table_id, name, owner_id
        self.ai_count, self.model, self.difficulty = ai_count, model, difficulty
        self.network, self.arena, self.model_data = network, arena, model_data
        self.humans = [owner_id]
        self.stacks = {owner_id: STARTING_CHIPS}
        self.phase, self.hand_no = "waiting", 0
        self.hand = self.current = None
        self.turn_id, self.turn_started = 0, 0
        self.seats, self.holes, self.board = {}, {}, []
        self.pot, self.street, self.history = 0, "Ready", []
        self.folded, self.all_in = set(), set()
        self.result = None
        self.hand_seed = self.effective_stack = None
        self.choices = []

    def checkpoint(self):
        """State plus the exact choices needed to replay a live generator."""
        return {"format": 1, "humans": self.humans, "stacks": self.stacks, "phase": self.phase,
                "hand_no": self.hand_no, "turn_id": self.turn_id,
                "turn_started": self.turn_started, "seats": self.seats,
                "holes": self.holes, "board": self.board, "pot": self.pot,
                "street": self.street, "history": self.history,
                "folded": sorted(self.folded), "all_in": sorted(self.all_in),
                "result": self.result, "hand_seed": self.hand_seed,
                "effective_stack": self.effective_stack, "choices": self.choices,
                "model_graph": self.model_data}

    @classmethod
    def from_record(cls, row, arena):
        saved = json.loads(row["state_json"])
        if saved.get("format") != 1:
            raise ValueError(f"Cannot restore table {row['id']}: unknown checkpoint format.")
        model_data = saved.get("model_graph") or arena.model_data.get(row["model"])
        if not model_data:
            raise ValueError(f"Cannot restore table {row['id']}: model {row['model']} is unavailable.")
        table = cls(row["id"], row["name"], row["owner_id"], row["ai_count"],
                    row["model"], row["difficulty"], load_export(model_data), arena, model_data)
        table.humans = saved["humans"]
        table.stacks = {int(key): value for key, value in saved["stacks"].items()}
        table.phase, table.hand_no = saved["phase"], saved["hand_no"]
        table.turn_id, table.turn_started = saved["turn_id"], saved["turn_started"]
        table.seats = {int(key): value for key, value in saved["seats"].items()}
        table.holes = {int(key): value for key, value in saved["holes"].items()}
        table.board, table.pot, table.street = saved["board"], saved["pot"], saved["street"]
        table.history = saved["history"]
        table.folded, table.all_in = set(saved["folded"]), set(saved["all_in"])
        table.result = saved["result"]
        if table.result:
            table.result["nets"] = {int(key): value for key, value in table.result["nets"].items()}
        table.hand_seed, table.effective_stack = saved["hand_seed"], saved["effective_stack"]
        table.choices = [tuple(choice) if isinstance(choice, list) else choice
                         for choice in saved["choices"]]
        if table.phase == "playing":
            table._restore_hand()
        return table

    def _set_policies(self):
        policies = iter(table_opponents(network_policy(self.network), self.ai_count,
                                        self.difficulty, self.hand_seed)) if self.ai_count else iter(())
        self.ai_policies = {actor: next(policies) for actor, seat in self.seats.items()
                            if seat["kind"] == "ai"}

    def _restore_hand(self):
        """Replay saved decisions without applying events or charging chips again."""
        self.hand = table_events(len(self.seats) - 1, self.hand_seed, self.effective_stack,
                                 frozenset(actor for actor, seat in self.seats.items()
                                           if seat["kind"] == "human"))
        self._set_policies()
        event = next(self.hand)
        choice_index = 0
        while True:
            if event["kind"] == "turn":
                if choice_index == len(self.choices):
                    if self.seats[event["actor"]]["kind"] != "human":
                        raise ValueError(f"Table {self.id} checkpoint stopped on an AI turn.")
                    self.current = event
                    return
                if self.seats[event["actor"]]["kind"] == "ai":
                    self.ai_policies[event["actor"]](event["features"], event["legal"])
                event = self.hand.send(self.choices[choice_index])
                choice_index += 1
            elif event["kind"] == "end":
                raise ValueError(f"Table {self.id} checkpoint ended before its saved turn.")
            else:
                event = next(self.hand)

    def summary(self):
        return {"id": self.id, "name": self.name, "phase": self.phase,
                "humans": len(self.humans), "capacity": 7 - self.ai_count,
                "ai_count": self.ai_count, "model": self.model}

    def join(self, user_id):
        if self.phase == "playing":
            raise GameError("Wait for the hand to finish before joining.")
        if len(self.humans) >= 7 - self.ai_count:
            raise GameError("This table is full.")
        self.humans.append(user_id)
        self.stacks[user_id] = STARTING_CHIPS

    def leave(self, user_id):
        if user_id not in self.humans:
            raise GameError("You are not at this table.", 403)
        if self.phase == "playing":
            raise GameError("Finish the hand before leaving.")
        self.humans.remove(user_id)
        self.stacks.pop(user_id)
        if user_id == self.owner_id and self.humans:
            self.owner_id = self.humans[0]

    def start(self, user_id):
        if user_id != self.owner_id:
            raise GameError("Only the table host can deal.", 403)
        if self.phase == "playing":
            raise GameError("This hand is still in progress.")
        if len(self.humans) + self.ai_count < 2:
            raise GameError("Wait for another human or add an AI player.")
        for human in self.humans:
            if self.stacks[human] == 0:
                self.stacks[human] = STARTING_CHIPS
        self.hand_no += 1
        self.seats = {}
        if self.ai_count:
            self.seats[0] = {"kind": "ai", "label": "AI 1"}
        else:
            second = self.humans[1]
            self.seats[0] = {"kind": "human", "user_id": second,
                             "label": self.arena.me(second)["username"]}
        self.seats[1] = {"kind": "human", "user_id": self.humans[0],
                         "label": self.arena.me(self.humans[0])["username"]}
        remaining_humans = self.humans[1:] if self.ai_count else self.humans[2:]
        actors = iter(range(2, len(self.humans) + self.ai_count))
        for human in remaining_humans:
            self.seats[next(actors)] = {"kind": "human", "user_id": human,
                                        "label": self.arena.me(human)["username"]}
        ai_number = 2 if self.ai_count else 1
        for actor in actors:
            self.seats[actor] = {"kind": "ai", "label": f"AI {ai_number}"}
            ai_number += 1
        self.effective_stack = min(self.stacks.values())
        self.hand_seed = secrets.randbits(32)
        self.choices = []
        self.hand = table_events(len(self.seats) - 1, self.hand_seed, self.effective_stack,
                                 frozenset(actor for actor, seat in self.seats.items()
                                           if seat["kind"] == "human"))
        self._set_policies()
        self.current = None
        self.phase, self.pot, self.street = "playing", 0, "Dealing"
        self.holes, self.board, self.history = {}, [], []
        self.folded, self.all_in = set(), set()
        self.result = None
        self._advance()
        self.arena.save_table(self)

    def _advance(self, choice=None):
        try:
            if self.current and self.current["kind"] == "turn":
                self.choices.append(choice)
                event = self.hand.send(choice)
            else:
                event = next(self.hand)
            while True:
                self.current = event
                kind = event["kind"]
                if kind == "start":
                    self.holes = {item["actor"]: [list(card) for card in item["hole"]]
                                  for item in event["players"]}
                    self.pot = event["pot"]
                    for seat in self.seats.values():
                        if seat["kind"] == "human":
                            self.stacks[seat["user_id"]] -= 1
                    self.history.append(f"All {len(self.seats)} players ante $1.")
                elif kind == "street":
                    self.board, self.pot = [list(card) for card in event["board"]], event["pot"]
                    self.street = ("Preflop", "Flop", "Turn", "River")[event["street"]]
                    self.history.append(f"— {self.street} —")
                elif kind == "turn":
                    self.turn_id += 1
                    self.turn_started = time()
                    if self.seats[event["actor"]]["kind"] == "human":
                        return
                    policy = self.ai_policies[event["actor"]]
                    choice = policy(event["features"], event["legal"])
                    self.choices.append(choice)
                    event = self.hand.send(choice)
                    continue
                elif kind == "action":
                    seat = self.seats[event["actor"]]
                    if seat["kind"] == "human":
                        self.stacks[seat["user_id"]] -= event["amount"]
                    if event["action"] == "fold":
                        self.folded.add(event["actor"])
                    if event["all_in"]:
                        self.all_in.add(event["actor"])
                    self.pot = event["pot"]
                    amount = f" ${event['amount']}" if event["amount"] else ""
                    self.history.append(f"{seat['label']}: {event['action']}{amount}. Pot ${self.pot}.")
                elif kind == "end":
                    nets = {}
                    for actor, seat in self.seats.items():
                        if seat["kind"] == "human":
                            user_id = seat["user_id"]
                            self.stacks[user_id] += event["payouts"][actor]
                            nets[user_id] = event["payouts"][actor] - event["paid"][actor]
                    self.arena.settle(self.id, self.hand_no, nets)
                    winners = [self.seats[actor]["label"] for actor in event["winners"]]
                    self.result = {"winners": winners, "nets": nets, "showdown": event["showdown"]}
                    self.history.append(f"{' and '.join(winners)} won the hand.")
                    self.phase = "finished"
                    self.hand = self.current = None
                    return
                event = next(self.hand)
        except StopIteration:
            raise RuntimeError("Hand ended without settlement.") from None

    def tick(self):
        if self.phase == "playing" and self.current and self.current["kind"] == "turn":
            if time() - self.turn_started > TURN_SECONDS:
                action = "fold" if "fold" in self.current["legal"] else "call"
                self.history.append(f"{self.seats[self.current['actor']]['label']} timed out.")
                self._advance(action)
                self.arena.save_table(self)

    def action(self, user_id, action, amount, turn_id):
        self.tick()
        if self.phase != "playing" or not self.current or self.current["kind"] != "turn":
            raise GameError("That turn is no longer available.")
        seat = self.seats[self.current["actor"]]
        if seat.get("user_id") != user_id or type(turn_id) is not int or turn_id != self.turn_id:
            raise GameError("That turn is no longer available.", 403)
        if action not in self.current["legal"]:
            raise GameError("Choose a legal action.")
        if action == "raise":
            if type(amount) is not int or not self.current["min_bet"] <= amount <= self.current["max_bet"]:
                raise GameError("Choose a whole-chip raise within the displayed limits.")
            action = (action, amount)
        self._advance(action)
        self.arena.save_table(self)

    def snapshot(self, user_id):
        self.tick()
        turn = self.current if self.phase == "playing" and self.current and self.current["kind"] == "turn" else None
        mine = turn and self.seats[turn["actor"]].get("user_id") == user_id
        players = []
        for actor, seat in sorted(self.seats.items()):
            show = seat.get("user_id") == user_id or (self.phase == "finished" and actor not in self.folded)
            players.append({"actor": actor, "label": seat["label"], "kind": seat["kind"],
                            "you": seat.get("user_id") == user_id,
                            "cards": self.holes.get(actor, []) if show else [None, None],
                            "folded": actor in self.folded, "all_in": actor in self.all_in,
                            "stack": self.stacks.get(seat.get("user_id"))})
        return {**self.summary(), "owner_id": self.owner_id, "your_id": user_id,
                "seated": user_id in self.humans, "host": user_id == self.owner_id,
                "members": [{"id": member, "username": self.arena.me(member)["username"],
                             "stack": self.stacks[member]} for member in self.humans],
                "hand_no": self.hand_no, "players": players, "board": self.board,
                "pot": self.pot, "street": self.street, "history": self.history[-100:],
                "turn_player": self.seats[turn["actor"]]["label"] if turn else None,
                "turn_id": self.turn_id, "legal": turn["legal"] if mine else [],
                "to_call": turn["to_call"] if mine else 0,
                "min_bet": turn["min_bet"] if mine else 0,
                "max_bet": turn["max_bet"] if mine else MAX_BET,
                "seconds_left": max(0, int(TURN_SECONDS - (time() - self.turn_started))) if turn else 0,
                "result": self.result}
